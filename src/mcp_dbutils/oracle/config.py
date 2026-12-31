"""Oracle configuration module"""
from dataclasses import dataclass
from typing import Any, Dict, Literal, Optional
from urllib.parse import urlparse

from ..config import ConnectionConfig, WritePermissions


def parse_url(url: str) -> Dict[str, Any]:
    """Parse an Oracle URL into connection parameters.

    Args:
        url: URL (e.g. oracle://host:port/service_name)

    Returns:
        Dictionary of host, port and service_name
    """
    if not url.startswith('oracle://'):
        raise ValueError("Invalid Oracle URL format")

    if '@' in url:
        raise ValueError("URL should not contain credentials. Please provide username and password separately.")

    parsed = urlparse(url)
    service_name = parsed.path.lstrip('/') if parsed.path else ''
    if not service_name:
        raise ValueError("Oracle service name must be specified in URL")

    return {
        'host': parsed.hostname or 'localhost',
        'port': str(parsed.port or 1521),
        'service_name': service_name,
    }


@dataclass
class OracleConfig(ConnectionConfig):
    user: str
    password: str
    host: str = 'localhost'
    port: str = '1521'
    service_name: Optional[str] = None
    dsn: Optional[str] = None
    local_host: Optional[str] = None
    type: Literal['oracle'] = 'oracle'
    url: Optional[str] = None
    writable: bool = False  # Whether write operations are allowed
    write_permissions: Optional[WritePermissions] = None  # Write permissions configuration

    def __post_init__(self) -> None:
        """Normalize string fields that YAML may parse as numbers (e.g. password)."""
        for field_name in ("user", "password", "host", "port", "service_name", "dsn"):
            value = getattr(self, field_name)
            if value is not None and not isinstance(value, str):
                setattr(self, field_name, str(value))

    @classmethod
    def _validate_connection_config(cls, configs: dict, db_name: str) -> dict:
        """Validate the Oracle connection configuration."""
        if not db_name:
            raise ValueError("Connection name must be specified")
        if db_name not in configs:
            available_dbs = list(configs.keys())
            raise ValueError(f"Connection configuration not found: {db_name}. Available configurations: {available_dbs}")

        db_config = configs[db_name]
        if 'type' not in db_config:
            raise ValueError("Connection configuration must include 'type' field")
        if db_config['type'] != 'oracle':
            raise ValueError(f"Configuration is not Oracle type: {db_config['type']}")

        if db_config.get('user') is None or db_config.get('user') == '':
            raise ValueError("User must be specified in connection configuration")
        if db_config.get('password') is None or db_config.get('password') == '':
            raise ValueError("Password must be specified in connection configuration")

        if 'url' not in db_config and not db_config.get('dsn'):
            if not db_config.get('host'):
                raise ValueError("Host must be specified in connection configuration")
            if not db_config.get('service_name'):
                raise ValueError("Service name must be specified in connection configuration")

        return db_config

    @classmethod
    def _create_config_from_url(cls, db_config: dict, local_host: Optional[str] = None) -> 'OracleConfig':
        params = parse_url(db_config['url'])
        return cls(
            user=db_config['user'],
            password=db_config['password'],
            host=params['host'],
            port=params['port'],
            service_name=params['service_name'],
            local_host=local_host,
            url=db_config['url'],
        )

    @classmethod
    def _create_config_from_params(cls, db_config: dict, local_host: Optional[str] = None) -> 'OracleConfig':
        return cls(
            user=db_config['user'],
            password=db_config['password'],
            host=db_config.get('host', 'localhost'),
            port=str(db_config.get('port', 1521)),
            service_name=db_config.get('service_name'),
            dsn=db_config.get('dsn'),
            local_host=local_host,
        )

    @classmethod
    def from_yaml(cls, yaml_path: str, db_name: str, local_host: Optional[str] = None) -> 'OracleConfig':
        """Create an Oracle configuration from a YAML file."""
        configs = cls.load_yaml_config(yaml_path)
        db_config = cls._validate_connection_config(configs, db_name)

        if 'url' in db_config:
            config = cls._create_config_from_url(db_config, local_host)
        else:
            config = cls._create_config_from_params(db_config, local_host)

        config.writable = db_config.get('writable', False)
        if config.writable and 'write_permissions' in db_config:
            config.write_permissions = WritePermissions(db_config['write_permissions'])

        config.debug = cls.get_debug_mode()
        return config

    @classmethod
    def from_url(cls, url: str, user: str, password: str,
                 local_host: Optional[str] = None,
                 writable: bool = False,
                 write_permissions: Optional[Dict[str, Any]] = None) -> 'OracleConfig':
        """Create an Oracle configuration from a URL and credentials."""
        params = parse_url(url)
        config = cls(
            user=user,
            password=password,
            host=params['host'],
            port=params['port'],
            service_name=params['service_name'],
            local_host=local_host,
            url=url,
            writable=writable,
        )
        if writable and write_permissions:
            config.write_permissions = WritePermissions(write_permissions)

        config.debug = cls.get_debug_mode()
        return config

    def _final_dsn(self) -> str:
        if self.dsn:
            return str(self.dsn)
        if not self.service_name:
            raise ValueError("Oracle service_name or dsn must be specified in connection configuration")
        host = self.local_host or self.host
        return f"{host}:{self.port}/{self.service_name}"

    def get_connection_params(self) -> Dict[str, Any]:
        """Get python-oracledb connection parameters (thin mode)"""
        params = {
            'user': self.user,
            'password': self.password,
            'dsn': self._final_dsn(),
        }
        return {k: v for k, v in params.items() if v is not None}

    def get_masked_connection_info(self) -> Dict[str, Any]:
        """Return masked connection information for logging"""
        return {
            'user': self.user,
            'host': self.local_host or self.host,
            'port': self.port,
            'service_name': self.service_name,
            'dsn': self.dsn,
        }
