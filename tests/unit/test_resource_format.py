"""format="json" reaches the list resources that build tables (GM-128)

query_resource took a `format` argument but never passed it on, so node(action="list",
format="json"), project(action="list", format="json") and query_resource(...,
format="json") answered with a text table.
"""

import ast
import inspect
import json
from types import SimpleNamespace

import pytest
from resources.resource_manager import ResourceManager
from tools.resource_tools import list_nodes, list_projects, query_resource

PID = "11111111-1111-1111-1111-111111111111"


class FakeGNS3:
    async def get_projects(self):
        return [{"project_id": PID, "name": "Lab A", "status": "opened"}]

    async def get_nodes(self, project_id):
        return [
            {
                "node_id": "n1",
                "name": "R1",
                "node_type": "qemu",
                "status": "started",
                "console_type": "telnet",
                "console": 5000,
            }
        ]

    async def get_templates(self):
        return [{"template_id": "t1", "name": "VPCS", "category": "guest", "template_type": "vpcs"}]

    async def get_links(self, project_id):
        return []


class FakeConsole:
    def list_sessions(self):
        return {
            "s1": {
                "node_name": "R1",
                "connected": True,
                "host": "192.0.2.10",
                "port": 5000,
                "created_at": "2026-12-09T10:00:00",
                "buffer_size": 12,
                "reconnects": 0,
                "last_error": None,
            }
        }


@pytest.fixture
def app():
    app = SimpleNamespace(gns3=FakeGNS3(), console=FakeConsole())
    app.resource_manager = ResourceManager(app)
    return app


async def test_node_list_json_is_a_json_array(app):
    nodes = json.loads(await list_nodes(app, PID, "json"))
    assert nodes == [
        {
            "name": "R1",
            "node_type": "qemu",
            "status": "started",
            "console_type": "telnet",
            "console": 5000,
            "uri": f"nodes://{PID}/n1",
        }
    ]


async def test_node_list_default_is_still_a_table(app):
    text = await list_nodes(app, PID)
    assert text.splitlines()[0].split() == [
        "name",
        "node_type",
        "status",
        "console_type",
        "console",
        "uri",
    ]


async def test_project_list_json(app):
    projects = json.loads(await list_projects(app, "json"))
    assert projects == [{"status": "opened", "name": "Lab A", "uri": f"projects://{PID}"}]


@pytest.mark.parametrize(
    "uri, field",
    [
        ("templates://", "name"),
        ("sessions://console/", "node_name"),
        (f"projects://{PID}/sessions/console/", "node_name"),
    ],
)
async def test_query_resource_json_for_table_lists(app, uri, field):
    items = json.loads(await query_resource(app.resource_manager, uri, "json"))
    assert isinstance(items, list) and items and field in items[0]


async def test_format_in_the_uri_wins(app):
    items = json.loads(await query_resource(app.resource_manager, f"nodes://{PID}/?format=json"))
    assert items[0]["name"] == "R1"


async def test_empty_list_as_json_is_an_empty_array(app):
    app.console.list_sessions = lambda: {}
    assert (
        json.loads(await query_resource(app.resource_manager, "sessions://console/", "json")) == []
    )


async def test_resources_without_format_ignore_it(app):
    # links:// always answers JSON; a format argument or ?format= must not break it
    for uri in (f"links://{PID}/", f"links://{PID}/?format=table"):
        assert json.loads(await query_resource(app.resource_manager, uri, "json")) == []


def test_every_table_handler_takes_format():
    """A handler whose implementation builds a table must accept `format`"""
    import resources.project_resources as project_resources
    import resources.session_resources as session_resources

    missing = []
    for _, handler_name in ResourceManager.ROUTES:
        handler = getattr(ResourceManager, handler_name)
        impl_name = f"{handler_name}_impl"
        impl = getattr(project_resources, impl_name, None) or getattr(
            session_resources, impl_name, None
        )
        if impl is None or "format_table(" not in inspect.getsource(impl):
            continue
        for func in (handler, impl):
            if "format" not in inspect.signature(func).parameters:
                missing.append(func.__qualname__)
    assert missing == []


def test_every_format_table_call_passes_format():
    """Taking `format` is not enough: the table call must pass it on (the console session
    list took it and still built a table)"""
    import resources.project_resources as project_resources
    import resources.session_resources as session_resources

    calls_without = []
    for module in (project_resources, session_resources):
        tree = ast.parse(inspect.getsource(module))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "format_table"
                and not any(k.arg == "format" for k in node.keywords)
            ):
                calls_without.append(f"{module.__name__}:{node.lineno}")
    assert calls_without == []
