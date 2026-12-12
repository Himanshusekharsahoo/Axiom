"""Root pytest configuration for AXIOM test environment.

Hardens test cache isolation, disables external network calls by default,
redirects cache directories away from user profiles, and safely prevents
LiteLLM DiskCache lock/permission failures in sandboxed and local test runners.
"""

import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock

# 1. Set isolated cache directories before any submodules import dspy or litellm
_axiom_test_cache_dir = os.path.join(tempfile.gettempdir(), "axiom_isolated_test_cache")
os.makedirs(_axiom_test_cache_dir, exist_ok=True)

os.environ.setdefault("XDG_CACHE_HOME", _axiom_test_cache_dir)
os.environ.setdefault("DSPY_CACHEDIR", _axiom_test_cache_dir)
os.environ.setdefault("LITELLM_CACHE_DIR", _axiom_test_cache_dir)
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")

# 2. Intercept LiteLLM cache instantiation to prevent sqlite3.OperationalError
try:
    import litellm
    from litellm.caching import caching as litellm_caching

    _OriginalCache = getattr(litellm_caching, "Cache", None)

    class IsolatedTestCache:
        """Safe wrapper around LiteLLM Cache redirecting diskcache to temp directory."""

        def __init__(self, *args, **kwargs):
            try:
                test_disk_dir = os.path.join(_axiom_test_cache_dir, "litellm_diskcache")
                os.makedirs(test_disk_dir, exist_ok=True)
                kwargs["disk_cache_dir"] = test_disk_dir
                if _OriginalCache is not None:
                    self._cache = _OriginalCache(*args, **kwargs)
                else:
                    self._cache = None
            except Exception:
                # If diskcache still encounters SQLite/permission locks in restricted sandbox
                self._cache = None

        def __getattr__(self, name):
            if self._cache is not None:
                return getattr(self._cache, name)
            return MagicMock()

    if _OriginalCache is not None:
        litellm_caching.Cache = IsolatedTestCache
    litellm.cache = None
    litellm.drop_params = True
    litellm.telemetry = False
except (ImportError, AttributeError):
    pass
