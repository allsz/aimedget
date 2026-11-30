"""
Faixas do mesmo álbum dividem a capa: a imagem é baixada uma vez por álbum (não por faixa). Singles, com álbum
próprio, continuam ganhando a própria capa. As etiquetas de álbum do player permitem achar a capa sem rede.
"""

import io
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

try:
    from app.services import media_worker as mw
except ModuleNotFoundError as exc:   # só falta de dependência; nome errado deve falhar, não pular
    raise unittest.SkipTest(f"dependências indisponíveis: {exc}")


def _img(tag: str) -> bytes:
    return (tag.encode() * 2000)[:4096]


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class AlbumCoverCacheTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        patches = [
            mock.patch.object(mw, "get_app_data_dir", lambda: self.tmp),
            mock.patch.object(mw, "_HD_ART_CACHE", {}),
            mock.patch.object(mw, "_ALBUM_ART_CACHE", {}),
            mock.patch.object(mw, "_ALBUM_LINKS", {}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        # Resultado da busca do Deezer por faixa: título -> (id do álbum, url da capa)
        self.catalog = {
            "Undrunk": (101, "https://cdn/brown.jpg"),
            "Residuals": (101, "https://cdn/brown.jpg"),
            "Holy Blindfold": (101, "https://cdn/brown.jpg"),
            "Single Song": (202, "https://cdn/single.jpg"),
        }
        self.downloads: list[str] = []
        self.searches = 0

        def fake_urlopen(req, timeout=None):
            url = req.full_url if hasattr(req, "full_url") else req
            self.searches += 1
            title = next((t for t in self.catalog if mw.urllib.parse.quote(t) in url), None)
            if title is None:
                return _Resp(json.dumps({"data": []}).encode())
            alb_id, cover = self.catalog[title]
            return _Resp(
                json.dumps(
                    {
                        "data": [
                            {
                                "title": title,
                                "artist": {"name": "Chris Brown"},
                                "album": {"id": alb_id, "cover_big": cover},
                            }
                        ]
                    }
                ).encode()
            )

        def fake_download(url):
            self.downloads.append(url)
            return _img(url)

        for p in (
            mock.patch.object(mw.urllib.request, "urlopen", fake_urlopen),
            mock.patch.object(mw, "_download", fake_download),
        ):
            p.start()
            self.addCleanup(p.stop)

    def _forget_memory(self):
        """Simula reabrir o app: só o disco sobrevive."""
        mw._HD_ART_CACHE.clear()
        mw._ALBUM_ART_CACHE.clear()
        mw._ALBUM_LINKS.clear()

    def test_tracks_of_same_album_download_cover_once(self):
        a = mw.fetch_online_album_art("Undrunk", "Chris Brown")
        b = mw.fetch_online_album_art("Residuals", "Chris Brown")
        c = mw.fetch_online_album_art("Holy Blindfold", "Chris Brown")
        self.assertEqual(self.downloads, ["https://cdn/brown.jpg"])
        self.assertTrue(a)
        self.assertEqual(a, b)
        self.assertEqual(a, c)
        # Uma imagem só no disco para o álbum inteiro
        imgs = [f for f in os.listdir(self.tmp + "/cover_cache") if f.endswith(".img")]
        self.assertEqual(len(imgs), 1)

    def test_single_gets_its_own_cover(self):
        alb = mw.fetch_online_album_art("Undrunk", "Chris Brown")
        single = mw.fetch_online_album_art("Single Song", "Chris Brown")
        self.assertEqual(self.downloads, ["https://cdn/brown.jpg", "https://cdn/single.jpg"])
        self.assertNotEqual(alb, single)

    def test_player_album_tag_skips_network_for_next_tracks(self):
        tag = mw.album_tag_key("BROWN", "Chris Brown")
        mw.fetch_online_album_art("Undrunk", "Chris Brown", tag)
        searches_before = self.searches
        got = mw.cached_cover("Residuals|Chris Brown", tag)
        self.assertEqual(got, _img("https://cdn/brown.jpg"))
        self.assertEqual(self.searches, searches_before)
        self.assertEqual(len(self.downloads), 1)

    def test_album_cache_survives_restart(self):
        tag = mw.album_tag_key("BROWN", "Chris Brown")
        mw.fetch_online_album_art("Undrunk", "Chris Brown", tag)
        self._forget_memory()
        # Pela etiqueta, sem busca
        self.assertEqual(mw.cached_cover("Residuals|Chris Brown", tag), _img("https://cdn/brown.jpg"))
        self._forget_memory()
        # Faixa já vista, sem etiqueta: pelo apontamento da faixa
        self.assertEqual(mw.cached_cover("Undrunk|Chris Brown"), _img("https://cdn/brown.jpg"))
        # Faixa nova do mesmo álbum, sem etiqueta: busca o texto, mas não baixa a imagem de novo
        mw.fetch_online_album_art("Residuals", "Chris Brown")
        self.assertEqual(len(self.downloads), 1)

    def test_native_cover_stored_once_per_album_tag(self):
        tag = mw.album_tag_key("BROWN", "Chris Brown")
        native = _img("native")
        mw.store_album_cover(tag, native, aliases=("Undrunk|Chris Brown",))
        self._forget_memory()
        self.assertEqual(mw.cached_cover("Residuals|Chris Brown", tag), native)
        self.assertEqual(mw.cached_cover("Undrunk|Chris Brown"), native)

    def test_online_cover_beats_native_cover_under_same_tag(self):
        # Caso real: o YT Music mandou um quadro do clipe espremido no quadrado, guardado sob a etiqueta do álbum,
        # e ele vencia a capa oficial da busca mesmo depois de reabrir o app
        tag = mw.album_tag_key("hate that i made you love me", "Ariana Grande")
        mw.fetch_online_album_art("Undrunk", "Chris Brown", tag)   # busca liga a etiqueta à capa oficial
        mw.store_album_cover(tag, _img("video-frame"))             # depois chegou o quadro do clipe
        self._forget_memory()
        self.assertEqual(mw.cached_cover("Outra|Ariana Grande", tag), _img("https://cdn/brown.jpg"))

    def test_native_tag_cover_still_used_when_nothing_online(self):
        tag = mw.album_tag_key("Local Album", "Banda")
        mw.store_album_cover(tag, _img("native"))
        self._forget_memory()
        self.assertEqual(mw.cached_cover("Faixa|Banda", tag), _img("native"))

    def test_web_sources_are_recognized(self):
        self.assertTrue(mw.is_web_source("chrome"))
        self.assertTrue(mw.is_web_source("308046b0af4a39cb"))   # Firefox
        self.assertTrue(mw.is_web_source("chrome._crx_cinhimbnkkghhklpknlkffjgod"))   # YT Music instalado
        self.assertFalse(mw.is_web_source("spotify.exe"))
        self.assertFalse(mw.is_web_source(""))

    def test_legacy_per_track_cover_still_read(self):
        legacy = _img("legacy")
        mw._save_cover_to_disk("Old Song|Chris Brown", legacy)
        self.assertEqual(mw.cached_cover("Old Song|Chris Brown"), legacy)

    def test_album_tag_key_needs_album_and_known_artist(self):
        self.assertEqual(mw.album_tag_key("", "Chris Brown"), "")
        self.assertEqual(mw.album_tag_key("BROWN", "", "Artista Desconhecido"), "")
        self.assertEqual(mw.album_tag_key("BROWN", "", "Chris Brown"), mw.album_tag_key(" brown ", "CHRIS  BROWN"))
        # Mesmo nome de álbum, artistas diferentes: chaves diferentes
        self.assertNotEqual(mw.album_tag_key("Greatest Hits", "A"), mw.album_tag_key("Greatest Hits", "B"))

    def test_skips_karaoke_and_picks_matching_artist_for_localized_collab(self):
        deezer_payload = {
            "data": [
                {
                    "title": "Go Crazy (In the Style Chris Brown & Young Thug) [Karaoke Version]",
                    "artist": {"name": "Instrumental Legends"},
                    "album": {"id": 999, "cover_big": "https://cdn/karaoke.jpg"},
                },
                {
                    "title": "Go Crazy",
                    "artist": {"name": "Chris Brown"},
                    "album": {"id": 555, "cover_big": "https://cdn/slime_and_b.jpg"},
                },
            ]
        }

        def fake_urlopen(req, timeout=None):
            return _Resp(json.dumps(deezer_payload).encode())

        with mock.patch.object(mw.urllib.request, "urlopen", fake_urlopen):
            got = mw.fetch_online_album_art("Go Crazy", "Chris Brown e Young Thug")

        self.assertEqual(got, _img("https://cdn/slime_and_b.jpg"))

    def test_falls_back_to_itunes_when_deezer_only_has_karaoke(self):
        def fake_urlopen(req, timeout=None):
            url = req.full_url if hasattr(req, "full_url") else req
            if "api.deezer.com" in url:
                return _Resp(json.dumps({
                    "data": [{
                        "title": "Go Crazy [Karaoke Version]",
                        "artist": {"name": "Instrumental Legends"},
                        "album": {"id": 999, "cover_big": "https://cdn/karaoke.jpg"},
                    }]
                }).encode())
            return _Resp(json.dumps({
                "resultCount": 1,
                "results": [{
                    "trackName": "Go Crazy",
                    "artistName": "Chris Brown & Young Thug",
                    "collectionId": 777,
                    "artworkUrl100": "https://cdn/itunes/100x100bb.jpg",
                }],
            }).encode())

        with mock.patch.object(mw.urllib.request, "urlopen", fake_urlopen):
            got = mw.fetch_online_album_art("Go Crazy", "Chris Brown e Young Thug")

        self.assertEqual(got, _img("https://cdn/itunes/600x600bb.jpg"))

    def test_instrumental_request_still_matches_instrumental_result(self):
        # (faixa pedida, artista pedido, título do candidato, artistas do candidato): 0.0 = rejeitado
        score_requested = mw._match_candidate(
            "Go Crazy (Instrumental)", "Chris Brown", "Go Crazy (Instrumental)", ["Chris Brown"]
        )
        score_unrequested = mw._match_candidate(
            "Go Crazy", "Chris Brown", "Go Crazy (Instrumental)", ["Instrumental Legends"]
        )
        self.assertGreater(score_requested, 0.9)
        self.assertEqual(score_unrequested, 0.0)

    def test_unrequested_variant_loses_to_the_original(self):
        original = mw._match_candidate("Go Crazy", "Chris Brown", "Go Crazy", ["Chris Brown"])
        remix = mw._match_candidate("Go Crazy", "Chris Brown", "Go Crazy (Remix)", ["Chris Brown"])
        self.assertGreater(original, remix)
        self.assertGreater(remix, 0.0)   # variação não pedida perde, mas não é descartada

    def test_collab_artist_split_is_the_same_for_query_and_candidates(self):
        self.assertEqual(mw._split_artists("Chris Brown e Young Thug"), ["Chris Brown", "Young Thug"])
        self.assertEqual(mw._split_artists("Bad Bunny y Jhay Cortez"), ["Bad Bunny", "Jhay Cortez"])
        self.assertEqual(mw._split_artists("Metro Boomin x Future"), ["Metro Boomin", "Future"])
        self.assertGreaterEqual(mw._artist_similarity("Chris Brown e Young Thug", ["Chris Brown"]), 1.0)


if __name__ == "__main__":
    unittest.main()
