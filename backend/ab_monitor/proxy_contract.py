"""Environment contract shared with the optional proxy child, with no imports."""

CREDFILE_ENV = "ANIPLAYER_PROXYGUARD_CREDFILE"
BLOCK_PRIVATE_ENV = "ANIPLAYER_PROXYGUARD_BLOCK_PRIVATE"
FILTERED_HOSTS_ENV = "ANIPLAYER_PROXYGUARD_FILTERED_HOSTS"

# Managed core takeover keys, shared by the egress selector and proxy-core settings.
CORE_ENABLED_KEY = "proxy_core_enabled"
CORE_USE_FOR_APP_KEY = "proxy_core_use_for_app"
CORE_PORT_KEY = "proxy_core_port"
CORE_DEFAULT_MIXED_PORT = 7896
