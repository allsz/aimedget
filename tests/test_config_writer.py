"""Gravação das configurações numa thread de disco (o caminho do app; a suíte grava na hora, veja conftest)."""

import importlib
import json
import os
import threading

import pytest

# O módulo, não a instância global que `app.core` exporta com o mesmo nome
cm = importlib.import_module("app.core.config_manager")


@pytest.fixture
def async_manager(tmp_path, monkeypatch):
    monkeypatch.setattr(cm, "SYNC_WRITES", False)
    monkeypatch.setattr(cm, "get_app_data_dir", lambda: str(tmp_path))
    manager = cm.ConfigManager()
    yield manager
    manager.flush_save()


def _on_disk(manager):
    with open(manager.config_path, encoding="utf-8") as f:
        return json.load(f)


def test_saves_are_coalesced_off_the_calling_thread_and_flush_writes_the_last(async_manager):
    for i in range(20):
        async_manager.set("probe", i)
    assert async_manager._writer_thread is not None
    assert async_manager._writer_thread is not threading.current_thread()
    async_manager.flush_save()
    assert _on_disk(async_manager)["probe"] == 19


def test_flush_waits_for_a_write_the_disk_thread_already_took(async_manager, monkeypatch):
    """A thread de disco pegou o conteúdo e está no meio da gravação: o flush espera por ela."""
    started, release = threading.Event(), threading.Event()
    real_write = cm.ConfigManager._write_disk

    def slow_write(*args):
        started.set()
        release.wait(2)
        real_write(*args)

    monkeypatch.setattr(cm.ConfigManager, "_write_disk", staticmethod(slow_write))
    async_manager.set("probe", "late")
    assert started.wait(2)
    threading.Timer(0.05, release.set).start()
    async_manager.flush_save()
    assert _on_disk(async_manager)["probe"] == "late"


def test_a_second_manager_reads_the_pending_save(async_manager):
    async_manager.set("probe", "fresh")
    other = cm.ConfigManager()
    assert other.get("probe") == "fresh"
    assert not other.fresh_install


def test_exit_flush_reaches_every_pending_manager(async_manager):
    async_manager.set("probe", "bye")
    cm.flush_all_pending()
    assert _on_disk(async_manager)["probe"] == "bye"
    assert os.path.exists(async_manager.config_path)
