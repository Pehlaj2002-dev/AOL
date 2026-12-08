"""AOL: agentic deep-research engine with verified citations."""

import warnings

__version__ = "0.1.0"

# Trafilatura tries to load urllib3's optional SOCKS proxy support on import; without PySocks, urllib3
# prints a DependencyWarning on every command. AOL does not use SOCKS proxies, so hide only that warning.
warnings.filterwarnings("ignore", message=r"SOCKS support in urllib3", module=r"urllib3\.contrib\.socks")
