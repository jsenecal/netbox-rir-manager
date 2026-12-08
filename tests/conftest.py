"""
Pytest configuration for netbox_rir_manager tests.
Sets up Django and NetBox environment for testing.
"""

import importlib
import os
import sys
from types import ModuleType
from unittest.mock import MagicMock

# Determine if we're in a Django-capable environment
# (NetBox on PYTHONPATH or in devcontainer)
_netbox_available = False
netbox_path = os.environ.get("PYTHONPATH", "/opt/netbox/netbox")
if os.path.isdir(netbox_path):
    if netbox_path not in sys.path:
        sys.path.insert(0, netbox_path)
    _netbox_available = True

# Mock regrws if not installed (for backend tests)
if "regrws" not in sys.modules:
    try:
        import regrws  # noqa: F401
    except ImportError:
        regrws_mod = ModuleType("regrws")
        regrws_api = ModuleType("regrws.api")
        regrws_api_core = ModuleType("regrws.api.core")
        regrws_api_core.Api = MagicMock()
        regrws_models = ModuleType("regrws.models")
        regrws_models.Error = type("Error", (), {})
        sys.modules["regrws"] = regrws_mod
        sys.modules["regrws.api"] = regrws_api
        sys.modules["regrws.api.core"] = regrws_api_core
        sys.modules["regrws.models"] = regrws_models

if _netbox_available:
    # Full Django setup for integration tests
    import pytest

    os.environ["DJANGO_SETTINGS_MODULE"] = "netbox.settings"

    is_ci = "GITHUB_ACTIONS" in os.environ

    if not is_ci:
        os.environ.setdefault("NETBOX_CONFIGURATION", "netbox.configuration_testing")

        from netbox import configuration_testing

        configuration_testing.DATABASES = {
            "default": {
                "ENGINE": "django.db.backends.postgresql",
                "NAME": os.environ.get("DB_NAME", "netbox"),
                "USER": os.environ.get("DB_USER", "netbox"),
                "PASSWORD": os.environ.get("DB_PASSWORD", ""),
                "HOST": os.environ.get("DB_HOST", "postgres"),
                "PORT": os.environ.get("DB_PORT", "5432"),
                "CONN_MAX_AGE": 300,
            }
        }

        # A dev environment that shares one PostgreSQL server across plugins
        # names a per-plugin test database here, so this suite's apps (NetBox's
        # dummy plugins included) never land in another plugin's test database.
        if test_db_name := os.environ.get("NETBOX_TEST_DB_NAME"):
            configuration_testing.DATABASES["default"]["TEST"] = {"NAME": test_db_name}

        configuration_testing.REDIS = {
            "tasks": {
                "HOST": os.environ.get("REDIS_HOST", "redis"),
                "PORT": int(os.environ.get("REDIS_PORT", 6379)),
                "PASSWORD": os.environ.get("REDIS_PASSWORD", ""),
                "DATABASE": int(os.environ.get("REDIS_DATABASE", 0)),
                "SSL": os.environ.get("REDIS_SSL", "False").lower() == "true",
            },
            "caching": {
                "HOST": os.environ.get("REDIS_CACHE_HOST", os.environ.get("REDIS_HOST", "redis")),
                "PORT": int(os.environ.get("REDIS_CACHE_PORT", os.environ.get("REDIS_PORT", 6379))),
                "PASSWORD": os.environ.get("REDIS_CACHE_PASSWORD", os.environ.get("REDIS_PASSWORD", "")),
                "DATABASE": int(os.environ.get("REDIS_CACHE_DATABASE", 1)),
                "SSL": os.environ.get("REDIS_CACHE_SSL", os.environ.get("REDIS_SSL", "False")).lower() == "true",
            },
        }

        if not hasattr(configuration_testing, "PLUGINS"):
            configuration_testing.PLUGINS = []
        if "netbox_rir_manager" not in configuration_testing.PLUGINS:
            configuration_testing.PLUGINS.append("netbox_rir_manager")

        if not hasattr(configuration_testing, "PLUGINS_CONFIG"):
            configuration_testing.PLUGINS_CONFIG = {}
        if "netbox_rir_manager" not in configuration_testing.PLUGINS_CONFIG:
            configuration_testing.PLUGINS_CONFIG["netbox_rir_manager"] = {}

    import django

    django.setup()

    @pytest.fixture
    def plugin_settings(settings):
        """Return a function that overrides some of the plugin's settings for one test.

        The other keys keep the values NetBox applied from default_settings.
        """

        def _override(**overrides):
            plugins_config = settings.PLUGINS_CONFIG
            settings.PLUGINS_CONFIG = {
                **plugins_config,
                "netbox_rir_manager": {**plugins_config["netbox_rir_manager"], **overrides},
            }

        return _override

    @pytest.fixture
    def reload_plugin_module(monkeypatch):
        """Return a function that drops a netbox_rir_manager submodule so the next import runs it again.

        It returns the freshly imported module, or None with load=False, for a test that wants the
        plugin itself to import it. The original module is restored after the test.
        """
        import netbox_rir_manager

        def _reload(name, load=True):
            module_name = f"netbox_rir_manager.{name}"
            importlib.import_module(module_name)  # loaded first so monkeypatch can restore it
            monkeypatch.delitem(sys.modules, module_name)
            monkeypatch.delattr(netbox_rir_manager, name)
            return importlib.import_module(module_name) if load else None

        return _reload

    @pytest.fixture
    def rir(db):
        """Create a test RIR (ARIN)."""
        from ipam.models import RIR

        return RIR.objects.create(name="ARIN", slug="arin", is_private=False)

    @pytest.fixture
    def rir_config(db, rir):
        """Create a test RIR config."""
        from netbox_rir_manager.models import RIRConfig

        return RIRConfig.objects.create(
            rir=rir,
            name="Test ARIN Config",
            org_handle="TESTORG-ARIN",
            is_active=True,
        )

    @pytest.fixture
    def aggregate(db, rir):
        """The 192.0.2.0/24 aggregate on the test RIR."""
        from ipam.models import Aggregate

        return Aggregate.objects.create(prefix="192.0.2.0/24", rir=rir)

    @pytest.fixture
    def mock_arin(monkeypatch):
        """Return a factory that replaces ARINBackend in one plugin module with a mock.

        mock_arin("views", find_net=...) patches netbox_rir_manager.views.ARINBackend and
        returns the mocked class. Its for_user_key builds the backend mock, also available as
        .backend. Each keyword sets the return value of that backend method; get_organization
        and find_net return None unless given, so ARIN holds nothing by default.
        """

        def _mock(module, **returns):
            backend_cls = MagicMock()
            backend = backend_cls.backend = backend_cls.for_user_key.return_value
            for method, value in {"get_organization": None, "find_net": None, **returns}.items():
                getattr(backend, method).return_value = value
            monkeypatch.setattr(f"netbox_rir_manager.{module}.ARINBackend", backend_cls)
            return backend_cls

        return _mock

    @pytest.fixture
    def rir_organization(db, rir_config):
        """Create a test RIR organization."""
        from netbox_rir_manager.models import RIRAddress, RIROrganization

        addr = RIRAddress.objects.create(
            city="Anytown",
            state_province="VA",
            postal_code="12345",
            country="US",
        )
        return RIROrganization.objects.create(
            rir_config=rir_config,
            handle="TESTORG-ARIN",
            name="Test Organization",
            address=addr,
        )

    @pytest.fixture
    def rir_contact(db, rir_config, rir_organization):
        """Create a test RIR contact."""
        from netbox_rir_manager.models import RIRContact

        return RIRContact.objects.create(
            rir_config=rir_config,
            handle="JD123-ARIN",
            contact_type="PERSON",
            first_name="John",
            last_name="Doe",
            email="jdoe@example.com",
            organization=rir_organization,
        )

    @pytest.fixture
    def rir_network(db, rir_config, rir_organization):
        """Create a test RIR network."""
        from netbox_rir_manager.models import RIRNetwork

        return RIRNetwork.objects.create(
            rir_config=rir_config,
            handle="NET-192-0-2-0-1",
            net_name="EXAMPLE-NET",
            organization=rir_organization,
        )

    @pytest.fixture
    def make_network(db, rir_config):
        """Return a factory for RIRNetworks on the test config; each needs its own handle."""
        from netbox_rir_manager.models import RIRNetwork

        def _make(handle, **fields):
            return RIRNetwork.objects.create(rir_config=rir_config, handle=handle, **fields)

        return _make

    @pytest.fixture
    def networks(make_network):
        """Two RIRNetworks whose handles differ from rir_network's."""
        return [make_network("NET-198-51-100-0-1"), make_network("NET-198-51-100-16-1")]

    @pytest.fixture
    def rir_user_key(db, admin_user, rir_config):
        """Create a test RIR user key."""
        from netbox_rir_manager.models import RIRUserKey

        return RIRUserKey.objects.create(
            user=admin_user,
            rir_config=rir_config,
            api_key="test-api-key-123",
        )

    @pytest.fixture
    def default_key(rir_config, rir_user_key):
        """Make the admin user's key the config's default key."""
        rir_config.default_key = rir_user_key
        rir_config.save()
        return rir_user_key

    @pytest.fixture
    def make_user(db):
        """Create a plain (non-admin) user by username."""
        from django.contrib.auth import get_user_model

        return lambda username: get_user_model().objects.create_user(username)

    @pytest.fixture
    def operator_key(rir_config, make_user):
        """A second user with their own key on the same config."""
        from netbox_rir_manager.models import RIRUserKey

        return RIRUserKey.objects.create(user=make_user("operator"), rir_config=rir_config, api_key="operator-key")

    @pytest.fixture
    def prefix_under_parent(rir, rir_config):
        """Build an aggregate with its parent RIRNetwork, and a tenanted prefix inside it."""
        from django.utils.text import slugify
        from ipam.models import Aggregate, Prefix
        from tenancy.models import Tenant

        from netbox_rir_manager.models import RIRNetwork

        def _make(aggregate, prefix, handle, tenant_name="Test Tenant", auto_reassign=False):
            agg = Aggregate.objects.create(prefix=aggregate, rir=rir)
            parent = RIRNetwork.objects.create(
                rir_config=rir_config, handle=handle, aggregate=agg, auto_reassign=auto_reassign
            )
            tenant = Tenant.objects.create(name=tenant_name, slug=slugify(tenant_name))
            pfx = Prefix.objects.create(prefix=prefix, tenant=tenant)
            return {"agg": agg, "parent": parent, "tenant": tenant, "prefix": pfx}

        return _make

    @pytest.fixture
    def rir_ticket(db, rir_config):
        """Create a test RIR ticket."""
        from django.utils import timezone

        from netbox_rir_manager.models import RIRTicket
        from tests.arin_payloads import EXISTING_TICKET

        return RIRTicket.objects.create(
            rir_config=rir_config,
            ticket_number=EXISTING_TICKET,
            ticket_type="IPV4_SIMPLE_REASSIGN",
            status="pending_review",
            created_date=timezone.now(),
        )

    @pytest.fixture
    def admin_user(db):
        """Create an admin user."""
        from django.contrib.auth import get_user_model

        User = get_user_model()
        return User.objects.create_superuser("admin", "admin@example.com", "password")

    @pytest.fixture
    def admin_client(admin_user):
        """Create an admin user and return a Django test client."""
        from django.test import Client

        client = Client()
        client.force_login(admin_user)
        return client

    @pytest.fixture
    def admin_api_client(admin_user):
        """Create an admin user and return a DRF API client."""
        from rest_framework.test import APIClient

        client = APIClient()
        client.force_authenticate(user=admin_user)
        return client

else:
    # Mock netbox for pure-Python tests (no Django needed)
    if "netbox" not in sys.modules:
        netbox = ModuleType("netbox")
        netbox_plugins = ModuleType("netbox.plugins")
        netbox_plugins.PluginConfig = type("PluginConfig", (), {})
        sys.modules["netbox"] = netbox
        sys.modules["netbox.plugins"] = netbox_plugins
