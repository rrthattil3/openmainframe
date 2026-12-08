"""Unit tests for configuration manager and schema validation."""

from pathlib import Path
import pytest
from omf.config.manager import ConfigManager
from omf.config.schema import OMFConfig, AiConfig, DatabaseConfig


def test_default_configuration():
    cfg = OMFConfig()
    assert cfg.database.backend == "sqlite"
    assert "sqlite" in cfg.database.sqlite_path
    assert "carddemo" not in cfg.database.sqlite_path.lower()
    assert cfg.application.name == "application"
    assert cfg.ai.enabled is False  # v3.0.1: deterministic-first default
    assert cfg.ai.provider == "grok"
    assert cfg.ai.cache_mode == "global"
    assert cfg.ai.repair_on_build_error is False
    assert cfg.compiler.engine == "gnucobol"
    assert cfg.terminal.show_keymap_bar is True
    assert "enter" in cfg.terminal.keymap["enter"]


def test_config_model_validation():
    cfg = OMFConfig(
        database=DatabaseConfig(backend="sqlite", sqlite_path="/tmp/test.db"),
        ai=AiConfig(enabled=True, provider="custom"),
    )
    assert cfg.database.backend == "sqlite"
    assert cfg.ai.enabled is True
    assert cfg.ai.provider == "custom"
