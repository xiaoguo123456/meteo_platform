"""Agent-Native CLI (qc-meteo)、一键安装脚本与 SKILL.md 渲染入口。

单一事实来源由 PyPI 包 ``qc-meteo`` 提供（见 xiaoguo123456/qc-meteo），
本模块仅透传其渲染函数，不再在服务端仓库维护第二份脚本拷贝。
"""
from __future__ import annotations

from qc_meteo.assets import render_cli_script, render_install_sh, render_skill_md

__all__ = ["render_cli_script", "render_install_sh", "render_skill_md"]
