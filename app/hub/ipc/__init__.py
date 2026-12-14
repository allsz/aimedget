"""IPC multi-processo entre o Daemon de Widgets (Processo 1) e o Aimedget Hub (Processo 2)."""

from app.hub.ipc.protocol import default_pipe_name
from app.hub.ipc.server import HubIpcServer
from app.hub.ipc.remote_bridge import RemoteServiceBridge
from app.hub.ipc.supervisor import HubProcessSupervisor, run_hub_process

__all__ = [
    "HubIpcServer",
    "HubProcessSupervisor",
    "RemoteServiceBridge",
    "default_pipe_name",
    "run_hub_process",
]
