"""Tests for Oracle configuration"""

import pytest
import yaml

from mcp_dbutils.oracle.config import OracleConfig, parse_url


def _write_config(tmp_path, connection):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"connections": {"test_oracle": connection}}))
    return str(path)


def test_basic_config_from_yaml(tmp_path):
    path = _write_config(tmp_path, {
        "type": "oracle",
        "host": "localhost",
        "port": 1521,
        "service_name": "FREEPDB1",
        "user": "test_user",
        "password": "test_pass",
    })

    config = OracleConfig.from_yaml(path, "test_oracle")
    assert config.type == "oracle"
    assert config.host == "localhost"
    assert config.port == "1521"
    assert config.service_name == "FREEPDB1"
    assert config.user == "test_user"
    assert config.password == "test_pass"
    assert config.get_connection_params() == {
        "user": "test_user",
        "password": "test_pass",
        "dsn": "localhost:1521/FREEPDB1",
    }
    masked = config.get_masked_connection_info()
    assert "password" not in masked
    assert masked["service_name"] == "FREEPDB1"


def test_dsn_config(tmp_path):
    path = _write_config(tmp_path, {
        "type": "oracle",
        "dsn": "mydb_high",
        "user": "test_user",
        "password": "test_pass",
    })

    config = OracleConfig.from_yaml(path, "test_oracle")
    assert config.dsn == "mydb_high"
    assert config.get_connection_params()["dsn"] == "mydb_high"


def test_url_config(tmp_path):
    path = _write_config(tmp_path, {
        "type": "oracle",
        "url": "oracle://oracle.example.com:1522/PRODDB",
        "user": "test_user",
        "password": "test_pass",
    })

    config = OracleConfig.from_yaml(path, "test_oracle")
    assert config.host == "oracle.example.com"
    assert config.port == "1522"
    assert config.service_name == "PRODDB"
    assert config.get_connection_params()["dsn"] == "oracle.example.com:1522/PRODDB"


def test_numeric_yaml_password_is_coerced_to_string(tmp_path):
    path = _write_config(tmp_path, {
        "type": "oracle",
        "host": "localhost",
        "port": 1521,
        "service_name": "FREEPDB1",
        "user": "test_user",
        "password": 123456,
    })

    config = OracleConfig.from_yaml(path, "test_oracle")
    assert config.password == "123456"
    assert isinstance(config.password, str)
    assert config.get_connection_params()["password"] == "123456"


def test_numeric_zero_password_is_accepted(tmp_path):
    path = _write_config(tmp_path, {
        "type": "oracle",
        "host": "localhost",
        "port": 1521,
        "service_name": "FREEPDB1",
        "user": "test_user",
        "password": 0,
    })

    config = OracleConfig.from_yaml(path, "test_oracle")
    assert config.password == "0"


@pytest.mark.parametrize("connection,error", [
    ({"type": "oracle", "password": "p"}, "User must be specified"),
    ({"type": "oracle", "user": "u"}, "Password must be specified"),
    ({"type": "oracle", "host": "localhost", "user": "u", "password": "p"}, "Service name must be specified"),
    ({"type": "oracle", "service_name": "FREEPDB1", "user": "u", "password": "p"}, "Host must be specified"),
    ({"type": "mysql", "host": "localhost", "service_name": "x", "user": "u", "password": "p"}, "not Oracle type"),
])
def test_invalid_config(tmp_path, connection, error):
    path = _write_config(tmp_path, connection)
    with pytest.raises(ValueError, match=error):
        OracleConfig.from_yaml(path, "test_oracle")


def test_writable_write_permissions(tmp_path):
    path = _write_config(tmp_path, {
        "type": "oracle",
        "host": "localhost",
        "port": 1521,
        "service_name": "FREEPDB1",
        "user": "test_user",
        "password": "test_pass",
        "writable": True,
        "write_permissions": {
            "tables": {"logs": {"operations": ["INSERT"]}},
            "default_policy": "read_only",
        },
    })

    config = OracleConfig.from_yaml(path, "test_oracle")
    assert config.writable is True
    assert config.write_permissions is not None
    assert config.write_permissions.is_operation_allowed("logs", "INSERT")
    assert not config.write_permissions.is_operation_allowed("logs", "DELETE")


def test_parse_url_errors():
    with pytest.raises(ValueError, match="Invalid Oracle URL format"):
        parse_url("postgresql://localhost:5432/db")
    with pytest.raises(ValueError, match="should not contain credentials"):
        parse_url("oracle://user:pass@localhost:1521/FREEPDB1")
    with pytest.raises(ValueError, match="service name must be specified"):
        parse_url("oracle://localhost:1521")


def test_from_url_classmethod():
    config = OracleConfig.from_url(
        "oracle://localhost:1521/FREEPDB1", "test_user", "test_pass", writable=True
    )
    assert config.host == "localhost"
    assert config.port == "1521"
    assert config.service_name == "FREEPDB1"
    assert config.writable is True
    assert config.get_connection_params()["dsn"] == "localhost:1521/FREEPDB1"
