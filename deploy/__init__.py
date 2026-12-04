"""Overstats 后端一键部署模块。

封装 Overstats 后端的自动化部署、生命周期管理、配置生成与卸载逻辑，
独立于 main.py，避免主插件文件臃肿。
"""
from .ops.browser_installer import BrowserInstaller
from .ops.manager import DeployManager, DeployResult, DeployStatus
from .ow.monitor import MonitorCollector, MonitorSSEQueue
from .ow.backend_metrics import BackendMetricsReader
from .ops.uninstaller import BackendUninstaller, UninstallResult

__all__ = [
    "BrowserInstaller",
    "DeployManager", "DeployResult", "DeployStatus",
    "MonitorCollector", "MonitorSSEQueue",
    "BackendMetricsReader",
    "BackendUninstaller", "UninstallResult",
]
