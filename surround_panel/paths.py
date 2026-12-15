"""Per-user file locations (XDG)."""
import os

HOME = os.path.expanduser("~")


def _xdg(var, default):
    return os.environ.get(var) or os.path.join(HOME, default)


def config_dir():
    d = os.path.join(_xdg("XDG_CONFIG_HOME", ".config"), "surround-panel")
    os.makedirs(d, exist_ok=True)
    return d


def pipewire_conf_dir(kind):
    """kind: 'pipewire-pulse', 'client', 'client-rt', 'pipewire'"""
    return os.path.join(_xdg("XDG_CONFIG_HOME", ".config"), "pipewire", f"{kind}.conf.d")


def wireplumber_conf_dir():
    return os.path.join(_xdg("XDG_CONFIG_HOME", ".config"), "wireplumber", "wireplumber.conf.d")


def cache_dir():
    d = os.path.join(_xdg("XDG_CACHE_HOME", ".cache"), "surround-panel")
    os.makedirs(d, exist_ok=True)
    return d


def ir_dir():
    d = os.path.join(cache_dir(), "ir")
    os.makedirs(d, exist_ok=True)
    return d


def backup_dir():
    d = os.path.join(_xdg("XDG_DATA_HOME", ".local/share"), "surround-panel", "backups")
    os.makedirs(d, exist_ok=True)
    return d


def systemd_user_dir():
    return os.path.join(_xdg("XDG_CONFIG_HOME", ".config"), "systemd", "user")


SETTINGS = lambda: os.path.join(config_dir(), "settings.json")
EFFECTS_CONF = lambda: os.path.join(config_dir(), "effects.conf")
SERVICE = "surround-panel-effects.service"
