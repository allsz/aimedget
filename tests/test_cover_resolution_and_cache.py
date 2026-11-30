"""
Testes determinísticos (100% offline) para resolução de capas e cache LRU/TTL em `media_worker.py`:
- Portão de elegibilidade antes da rede (zero chamadas e zero gravações para abas sem artista confiável).
- Validação de candidatos Deezer/iTunes por título + artista (precisão > recall em vídeos de X/Kick/Twitch/YouTube).
- Recall em casos reais de música (feat., Official Video, acentos, uploads "Artista - Título", fallback iTunes).
- Cache compartilhado por álbum com LRU em memória, cache negativo, TTL + teto de bytes em disco e limpeza de órfãos.
"""

from collections import OrderedDict
import io
import json
import os
import shutil
import tempfile
import time
import unittest
from unittest import mock

try:
    from app.services import media_worker as mw
except ModuleNotFoundError as exc:
    raise unittest.SkipTest(f"dependências indisponíveis: {exc}")


def _img(tag: str, size: int = 4096) -> bytes:
    raw = (tag.encode("utf-8") * ((size // max(1, len(tag))) + 2))[:size]
    return raw


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _dir_total_bytes(path: str) -> int:
    if not os.path.isdir(path):
        return 0
    return sum(
        entry.stat().st_size
        for entry in os.scandir(path)
        if entry.is_file()
    )


def _dir_files(path: str) -> list[str]:
    if not os.path.isdir(path):
        return []
    return sorted(entry.name for entry in os.scandir(path) if entry.is_file())


class _BaseCoverTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cache_dir = os.path.join(self.tmp, "cover_cache")
        patches = [
            mock.patch.object(mw, "get_app_data_dir", lambda: self.tmp),
            mock.patch.object(mw, "_HD_ART_CACHE", OrderedDict()),
            mock.patch.object(mw, "_ALBUM_ART_CACHE", OrderedDict()),
            mock.patch.object(mw, "_ALBUM_LINKS", OrderedDict()),
            mock.patch.object(mw, "_STACK_EXTRAS_CACHE", OrderedDict()),
            mock.patch.object(mw, "_ARTIST_COVERS_CACHE", OrderedDict()),
            mock.patch.object(mw, "_NEGATIVE_LOOKUP_CACHE", OrderedDict()),
            mock.patch.object(mw, "_LAST_DISK_PRUNE_AT", 0.0),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(shutil.rmtree, self.tmp, True)


class CoverLookupPrecisionAndRecallTests(_BaseCoverTest):
    def _mock_http(self, deezer_items=None, itunes_results=None, extra_downloads=None):
        """Mocka urllib.request.urlopen e mw._download registrando cada chamada."""
        calls = {"deezer": 0, "itunes": 0, "downloads": [], "extra_downloads": []}
        deezer_items = deezer_items or []
        itunes_results = itunes_results or []
        extra_downloads = extra_downloads or {}

        def fake_urlopen(req, timeout=None):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if "api.deezer.com/search" in url:
                calls["deezer"] += 1
                items = deezer_items(url) if callable(deezer_items) else deezer_items
                return _Resp(json.dumps({"data": items}).encode("utf-8"))
            if "itunes.apple.com/search" in url:
                calls["itunes"] += 1
                results = itunes_results(url) if callable(itunes_results) else itunes_results
                return _Resp(json.dumps({"resultCount": len(results), "results": results}).encode("utf-8"))
            calls["extra_downloads"].append(url)
            payload = extra_downloads.get(url, _img(url, size=2048))
            return _Resp(payload)

        def fake_download(url):
            calls["downloads"].append(url)
            return _img(url, size=4096)

        p1 = mock.patch.object(mw.urllib.request, "urlopen", fake_urlopen)
        p2 = mock.patch.object(mw, "_download", fake_download)
        p1.start()
        p2.start()
        self.addCleanup(p1.stop)
        self.addCleanup(p2.stop)
        return calls

    # --- 1. Portão de elegibilidade (zero chamadas de rede e zero cache) ---

    def test_artistless_x_tab_makes_zero_network_calls_and_writes_nothing(self):
        # Caso real do bug: aba do X com vídeo, título "(2) History / X" e artista vazio/"Artista Desconhecido"
        calls = self._mock_http(
            deezer_items=[
                {
                    "title": "History X",
                    "artist": {"name": "Franco"},
                    "album": {"id": 999, "title": "Franco History X", "cover_big": "https://cdn/franco.jpg"},
                }
            ]
        )
        for artist in ("", "Artista Desconhecido", "Unknown Artist", "YouTube", "Chrome"):
            self.assertEqual(mw.fetch_online_album_art("(2) History / X", artist), b"")
            self.assertEqual(mw.fetch_stack_extras("(2) History / X", artist), ("", []))
        self.assertEqual(calls["deezer"], 0)
        self.assertEqual(calls["itunes"], 0)
        self.assertEqual(calls["downloads"], [])
        self.assertEqual(_dir_files(self.cache_dir), [])

    def test_poisoned_legacy_disk_cache_is_bypassed_for_artistless_keys(self):
        # Simula cache contaminado deixado por versão anterior em disco (cov_ e lnk_->alb_)
        track_key = "(2) History / X|Artista Desconhecido"
        mw._save_cover_to_disk(track_key, _img("franco-poison"))
        mw.store_album_cover("deezer:999", _img("franco-poison-alb"), aliases=(track_key,))
        mw._HD_ART_CACHE.clear()
        mw._ALBUM_ART_CACHE.clear()
        mw._ALBUM_LINKS.clear()

        calls = self._mock_http()
        self.assertEqual(mw.cached_cover(track_key), b"")
        self.assertEqual(mw.fetch_online_album_art("(2) History / X", "Artista Desconhecido"), b"")
        self.assertEqual(calls["deezer"], 0)
        self.assertEqual(calls["itunes"], 0)

    # --- 2. Validação de candidatos nos casos reais não-musicais de test_music_detection_tiers.py ---

    def test_non_music_browser_payloads_reject_unrelated_deezer_and_itunes_matches(self):
        # Mesmo quando o Deezer/iTunes devolve resultados soltos para termos do título ou handle, nada é aceito
        non_music_cases = [
            (
                "Fixing a Claude-generated UI with obsessive",
                "Haz",
                [
                    {"title": "Obsessive", "artist": {"name": "Haz"}, "album": {"id": 1, "cover_big": "https://cdn/1.jpg"}},
                    {"title": "Fixing", "artist": {"name": "Haze"}, "album": {"id": 2, "cover_big": "https://cdn/2.jpg"}},
                ],
                [{"trackName": "Obsessive Love", "artistName": "Haz", "collectionId": 10, "artworkUrl100": "https://it/100x100bb.jpg"}],
            ),
            (
                "O DESBLOQUEIO DO SWITCH 2 ESTÁ FORA DE CONTROLE",
                "Senhor Linguica",
                [
                    {"title": "Fora de Controle", "artist": {"name": "MC Fulano"}, "album": {"id": 3, "cover_big": "https://cdn/3.jpg"}},
                ],
                [{"trackName": "Fora de Controle", "artistName": "Outro Artista", "collectionId": 11, "artworkUrl100": "https://it/100x100bb.jpg"}],
            ),
            (
                "Red Bull Ladeira Abaixo Edição Geek",
                "Baiano",
                [
                    {"title": "Ladeira Abaixo", "artist": {"name": "Banda Baiano"}, "album": {"id": 4, "cover_big": "https://cdn/4.jpg"}},
                    {"title": "Baiano", "artist": {"name": "Baiano"}, "album": {"id": 5, "cover_big": "https://cdn/5.jpg"}},
                ],
                [],
            ),
            (
                "daniels Live Stream - Watch Live on KICK",
                "",
                [
                    {"title": "Watch", "artist": {"name": "Billie Eilish"}, "album": {"id": 6, "cover_big": "https://cdn/6.jpg"}},
                ],
                [],
            ),
            (
                "WorkAdventure VIRTUAL WORKPLACES",
                "WorkAdventure",
                [
                    {"title": "Virtual Insanity", "artist": {"name": "Jamiroquai"}, "album": {"id": 7, "cover_big": "https://cdn/7.jpg"}},
                ],
                [],
            ),
        ]

        for title, artist, dz_items, it_items in non_music_cases:
            with self.subTest(title=title, artist=artist):
                mw._NEGATIVE_LOOKUP_CACHE.clear()
                calls = self._mock_http(deezer_items=dz_items, itunes_results=it_items)
                self.assertEqual(mw.fetch_online_album_art(title, artist), b"")
                self.assertEqual(mw.fetch_stack_extras(title, artist), ("", []))
                self.assertEqual(calls["downloads"], [])
                self.assertEqual(calls["extra_downloads"], [])
                self.assertEqual(_dir_files(self.cache_dir), [])

    # --- 3. Recall em músicas reais (candidato não-zero, feat., Official Video, acentos, Artista - Título, iTunes) ---

    def test_scans_past_unrelated_first_result_to_pick_verified_candidate(self):
        calls = self._mock_http(
            deezer_items=[
                {
                    "title": "Residuals (Piano Tribute)",
                    "artist": {"name": "Piano Tribute Players"},
                    "album": {"id": 500, "title": "Tributes", "cover_big": "https://cdn/tribute.jpg"},
                },
                {
                    "title": "Residuals",
                    "artist": {"name": "Chris Brown"},
                    "album": {"id": 501, "title": "11:11 (Deluxe)", "cover_big": "https://cdn/real.jpg"},
                },
            ]
        )
        art = mw.fetch_online_album_art("Residuals", "Chris Brown")
        self.assertEqual(art, _img("https://cdn/real.jpg"))
        self.assertEqual(calls["downloads"], ["https://cdn/real.jpg"])

    def test_real_music_edge_cases_match_cleanly(self):
        cases = [
            # (query_title, query_artist, deezer_title, deezer_artist, album_id, cover_url)
            (
                "Instant Crush (Official Video) (feat. Julian Casablancas)",
                "Daft Punk",
                "Instant Crush (feat. Julian Casablancas)",
                "Daft Punk",
                701,
                "https://cdn/ram.jpg",
            ),
            (
                "Tim Maia – Não Quero Dinheiro (Áudio Oficial)",
                "YouTube",
                "Nao Quero Dinheiro",
                "Tim Maia",
                702,
                "https://cdn/tim.jpg",
            ),
            (
                "Brent Faiyaz - butterflies. (Part 1 Only)",
                "Artista Desconhecido",
                "butterflies. (Part 1 Only)",
                "Brent Faiyaz",
                703,
                "https://cdn/brent.jpg",
            ),
            (
                "Aquarela do Brasil",
                "João Gilberto",
                "Aquarela do Brasil (Remastered 2019)",
                "Joao Gilberto",
                704,
                "https://cdn/joao.jpg",
            ),
            (
                "One Kiss",
                "Calvin Harris",
                "One Kiss (with Dua Lipa)",
                "Calvin Harris & Dua Lipa",
                705,
                "https://cdn/onekiss.jpg",
            ),
            (
                "Daft Punk - Instant Crush (Official Video)",
                "Daft Punk",
                "Instant Crush (feat. Julian Casablancas)",
                "Daft Punk",
                706,
                "https://cdn/ram2.jpg",
            ),
        ]

        for q_title, q_artist, dz_title, dz_artist, alb_id, url in cases:
            with self.subTest(q_title=q_title, q_artist=q_artist):
                calls = self._mock_http(
                    deezer_items=[
                        {
                            "title": dz_title,
                            "artist": {"name": dz_artist},
                            "album": {"id": alb_id, "title": "Album", "cover_big": url},
                        }
                    ]
                )
                art = mw.fetch_online_album_art(q_title, q_artist)
                self.assertEqual(art, _img(url))
                self.assertEqual(calls["downloads"], [url])

    def test_itunes_fallback_verifies_candidate_and_upgrades_resolution(self):
        calls = self._mock_http(
            deezer_items=[
                {
                    "title": "Wrong Song",
                    "artist": {"name": "Wrong Artist"},
                    "album": {"id": 1, "cover_big": "https://cdn/wrong.jpg"},
                }
            ],
            itunes_results=[
                {
                    "trackName": "Dearly Beloved - KINGDOM HEARTS III Version",
                    "artistName": "Yoko Shimomura",
                    "collectionId": 888,
                    "artworkUrl100": "https://is1.mzstatic.com/art/100x100bb.jpg",
                }
            ],
        )
        art = mw.fetch_online_album_art("Dearly Beloved - KINGDOM HEARTS III Version", "Yoko Shimomura")
        self.assertEqual(art, _img("https://is1.mzstatic.com/art/600x600bb.jpg"))
        self.assertEqual(calls["downloads"], ["https://is1.mzstatic.com/art/600x600bb.jpg"])

    def test_fetch_stack_extras_filters_secondary_covers_to_matching_artist(self):
        calls = self._mock_http(
            deezer_items=[
                {
                    "title": "Residuals",
                    "artist": {"name": "Chris Brown"},
                    "album": {"id": 10, "title": "11:11", "cover_medium": "https://cdn/primary.jpg"},
                },
                {
                    "title": "Residuals Cover",
                    "artist": {"name": "Random Karaoke"},
                    "album": {"id": 11, "title": "Karaoke", "cover_medium": "https://cdn/karaoke.jpg"},
                },
                {
                    "title": "Under The Influence",
                    "artist": {"name": "Chris Brown"},
                    "album": {"id": 12, "title": "Indigo", "cover_medium": "https://cdn/indigo.jpg"},
                },
                {
                    "title": "Loyal",
                    "artist": {"name": "Chris Brown"},
                    "album": {"id": 13, "title": "X", "cover_medium": "https://cdn/x.jpg"},
                },
            ]
        )
        album_name, extras = mw.fetch_stack_extras("Residuals", "Chris Brown")
        self.assertEqual(album_name, "11:11")
        self.assertEqual(len(extras), 2)
        self.assertEqual(calls["extra_downloads"], ["https://cdn/indigo.jpg", "https://cdn/x.jpg"])


class SmartCacheLruTtlAndNegativeCacheTests(_BaseCoverTest):
    # --- 4. Cache negativo em memória ---

    def test_negative_cache_avoids_repeat_network_calls_on_semantic_miss(self):
        searches = 0

        def fake_urlopen(req, timeout=None):
            nonlocal searches
            searches += 1
            return _Resp(json.dumps({"data": [], "resultCount": 0, "results": []}).encode("utf-8"))

        with mock.patch.object(mw.urllib.request, "urlopen", fake_urlopen):
            self.assertEqual(mw.fetch_online_album_art("Fixing a Claude-generated UI with obsessive", "Haz"), b"")
            first_count = searches
            self.assertGreater(first_count, 0)
            # Segunda consulta imediata: cai no cache negativo em memória, zero chamadas de rede
            self.assertEqual(mw.fetch_online_album_art("Fixing a Claude-generated UI with obsessive", "Haz"), b"")
            self.assertEqual(searches, first_count)

            # Mesmo comportamento para fetch_stack_extras
            self.assertEqual(mw.fetch_stack_extras("Fixing a Claude-generated UI with obsessive", "Haz"), ("", []))
            after_extras_first = searches
            self.assertGreater(after_extras_first, first_count)
            self.assertEqual(mw.fetch_stack_extras("Fixing a Claude-generated UI with obsessive", "Haz"), ("", []))
            self.assertEqual(searches, after_extras_first)

    def test_transient_network_error_does_not_poison_negative_cache(self):
        attempts = 0

        def flaky_urlopen(req, timeout=None):
            nonlocal attempts
            attempts += 1
            if attempts <= 2:
                raise OSError("sem rede")
            return _Resp(
                json.dumps(
                    {
                        "data": [
                            {
                                "title": "Undrunk",
                                "artist": {"name": "Chris Brown"},
                                "album": {"id": 101, "cover_big": "https://cdn/brown.jpg"},
                            }
                        ]
                    }
                ).encode("utf-8")
            )

        with (
            mock.patch.object(mw.urllib.request, "urlopen", flaky_urlopen),
            mock.patch.object(mw, "_download", lambda url: _img(url)),
        ):
            self.assertEqual(mw.fetch_online_album_art("Undrunk", "Chris Brown"), b"")
            # Rede voltou: não ficou preso no cache negativo
            self.assertEqual(mw.fetch_online_album_art("Undrunk", "Chris Brown"), _img("https://cdn/brown.jpg"))

    # --- 5. Limites LRU em memória ---

    def test_in_memory_caches_are_bounded_lru(self):
        with (
            mock.patch.object(mw, "_MEM_ALBUM_ART_MAX", 2),
            mock.patch.object(mw, "_MEM_HD_ART_MAX", 2),
            mock.patch.object(mw, "_MEM_ALBUM_LINKS_MAX", 2),
        ):
            mw.store_album_cover("deezer:1", _img("a1"), aliases=("T1|Art",))
            mw.store_album_cover("deezer:2", _img("a2"), aliases=("T2|Art",))
            # Hit em deezer:1 move para o fim do LRU, tornando deezer:2 o menos recente
            self.assertEqual(mw._album_cover("deezer:1"), _img("a1"))
            mw.store_album_cover("deezer:3", _img("a3"), aliases=("T3|Art",))

            self.assertEqual(len(mw._ALBUM_ART_CACHE), 2)
            self.assertIn("deezer:1", mw._ALBUM_ART_CACHE)
            self.assertIn("deezer:3", mw._ALBUM_ART_CACHE)
            self.assertNotIn("deezer:2", mw._ALBUM_ART_CACHE)
            self.assertLessEqual(len(mw._ALBUM_LINKS), 2)

            # Também respeita teto LRU para extras e capas por artista
            mw._lru_set(mw._STACK_EXTRAS_CACHE, "k1", ("A1", []), 2)
            mw._lru_set(mw._STACK_EXTRAS_CACHE, "k2", ("A2", []), 2)
            mw._lru_get(mw._STACK_EXTRAS_CACHE, "k1")
            mw._lru_set(mw._STACK_EXTRAS_CACHE, "k3", ("A3", []), 2)
            self.assertEqual(list(mw._STACK_EXTRAS_CACHE.keys()), ["k1", "k3"])

            mw._lru_set(mw._ARTIST_COVERS_CACHE, "a1", [_img("x1", 1024)], 2)
            mw._lru_set(mw._ARTIST_COVERS_CACHE, "a2", [_img("x2", 1024)], 2)
            mw._lru_set(mw._ARTIST_COVERS_CACHE, "a3", [_img("x3", 1024)], 2)
            self.assertEqual(list(mw._ARTIST_COVERS_CACHE.keys()), ["a2", "a3"])

    # --- 6. Poda em disco por TTL, limite de bytes (LRU + os.utime) e limpeza de órfãos ---

    def test_disk_ttl_evicts_expired_albums_legacy_and_extras_and_sweeps_orphan_links(self):
        mw.store_album_cover("deezer:old", _img("old"), aliases=("OldA|Art", "OldB|Art"))
        mw.store_album_cover("deezer:fresh", _img("fresh"), aliases=("Fresh|Art",))
        mw._save_cover_to_disk("LegacyOld|Art", _img("legacy"))
        mw._save_extras_to_disk("OldExt|Art", "Old Album", [_img("e1", 1024), _img("e2", 1024)])

        now = time.time()
        old_ts = now - 40 * 86400   # 40 dias atrás (> 30 dias)
        old_alb = mw._album_path("deezer:old")
        legacy_cov = os.path.join(self.cache_dir, f"cov_{mw._track_hash('LegacyOld|Art')}.img")
        ext_h = mw._track_hash("OldExt|Art")
        ext_files = [
            os.path.join(self.cache_dir, f"ext_{ext_h}.json"),
            os.path.join(self.cache_dir, f"ext_{ext_h}_0.img"),
            os.path.join(self.cache_dir, f"ext_{ext_h}_1.img"),
        ]
        for p in [old_alb, legacy_cov, *ext_files]:
            os.utime(p, (old_ts, old_ts))

        stats = mw.prune_disk_cache(force=True, now=now)
        self.assertEqual(stats["expired"], 3)    # 1 alb + 1 cov + 1 grupo ext
        self.assertEqual(stats["orphans"], 2)    # OldA e OldB apontavam para deezer:old

        self.assertFalse(os.path.exists(old_alb))
        self.assertFalse(os.path.exists(mw._link_path("OldA|Art")))
        self.assertFalse(os.path.exists(mw._link_path("OldB|Art")))
        self.assertFalse(os.path.exists(legacy_cov))
        for p in ext_files:
            self.assertFalse(os.path.exists(p))

        # Álbum recente e seu ponteiro permanecem intactos
        self.assertTrue(os.path.exists(mw._album_path("deezer:fresh")))
        self.assertTrue(os.path.exists(mw._link_path("Fresh|Art")))

    def test_disk_lru_byte_budget_keeps_recently_hit_album_and_sweeps_evicted_links(self):
        # Cria 3 álbuns de 4096 bytes cada (~12 KB total + links)
        mw.store_album_cover("deezer:A", _img("A", 4096), aliases=("SongA|Art",))
        mw.store_album_cover("deezer:B", _img("B", 4096), aliases=("SongB|Art",))
        mw.store_album_cover("deezer:C", _img("C", 4096), aliases=("SongC|Art",))

        now = time.time()
        os.utime(mw._album_path("deezer:A"), (now - 300, now - 300))
        os.utime(mw._album_path("deezer:B"), (now - 200, now - 200))
        os.utime(mw._album_path("deezer:C"), (now - 100, now - 100))

        # Limpa memória e toca SongA: cached_cover lê do disco e faz os.utime em deezer:A
        mw._HD_ART_CACHE.clear()
        mw._ALBUM_ART_CACHE.clear()
        mw._ALBUM_LINKS.clear()
        self.assertEqual(mw.cached_cover("SongA|Art"), _img("A", 4096))

        # Orçamento para 2 álbuns + links: B (t-200) é o menos recente e deve sair; A (tocado) e C ficam
        budget = 9000
        with mock.patch.object(mw, "_DISK_CACHE_MAX_BYTES", budget):
            stats = mw.prune_disk_cache(force=True)

        self.assertEqual(stats["evicted"], 1)
        self.assertEqual(stats["orphans"], 1)
        self.assertLessEqual(_dir_total_bytes(self.cache_dir), budget)
        self.assertTrue(os.path.exists(mw._album_path("deezer:A")))
        self.assertTrue(os.path.exists(mw._link_path("SongA|Art")))
        self.assertTrue(os.path.exists(mw._album_path("deezer:C")))
        self.assertTrue(os.path.exists(mw._link_path("SongC|Art")))
        self.assertFalse(os.path.exists(mw._album_path("deezer:B")))
        self.assertFalse(os.path.exists(mw._link_path("SongB|Art")))

    def test_disk_prune_is_throttled_unless_forced(self):
        mw.store_album_cover("deezer:1", _img("1", 4096), aliases=("S1|Art",))
        mw.store_album_cover("deezer:2", _img("2", 4096), aliases=("S2|Art",))
        with (
            mock.patch.object(mw, "_DISK_CACHE_MAX_BYTES", 5000),
            mock.patch.object(mw, "_DISK_PRUNE_INTERVAL_SECONDS", 300.0),
        ):
            # Primeira poda (forçada) define _LAST_DISK_PRUNE_AT
            mw.prune_disk_cache(force=True)
            # Adiciona mais um álbum; poda não forçada dentro do intervalo não varre imediatamente
            mw.store_album_cover("deezer:3", _img("3", 4096), aliases=("S3|Art",))
            stats = mw.prune_disk_cache(force=False)
            self.assertEqual(stats, {"expired": 0, "evicted": 0, "orphans": 0})
            self.assertTrue(os.path.exists(mw._album_path("deezer:3")))


if __name__ == "__main__":
    unittest.main()
