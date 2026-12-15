import platform
from datetime import datetime
from importlib.metadata import version
from os import getenv
from pathlib import Path
from uuid import uuid4

import allure
import pytest

from api_client import ApiClient
from testdata import GROUP_BUY_CREDITS, GROUP_BUY_GOODS_ID, GROUP_BUY_GOODS_NAME, NO_CREDIT_USER_PREFIX


def pytest_addoption(parser):
    parser.addoption(
        "--release-gate", action="store_true",
        help="Require the complete API and Agent suites for a release build"
    )
    parser.addoption(
        "--base-url",
        action="store",
        default="http://127.0.0.1:8091",
        help="DrawIOAgent 服务的基础地址"
    )
    parser.addoption(
        "--group-buy-base-url",
        action="store",
        default="http://127.0.0.1:8092",
        help="拼团服务基础地址"
    )
    parser.addoption(
        "--drawio-callback-base-url",
        action="store",
        default=None,
        help="拼团服务回调 DrawIOAgent 时使用的内部地址"
    )


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(items):
    items.sort(key=lambda item: item.get_closest_marker("agent_eval") is not None)
    for item in items:
        suite = "Agent 评测" if item.get_closest_marker("agent_eval") else "接口回归"
        item.add_marker(allure.parent_suite(suite))


def _check_release_gate(session):
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    passed = {report.nodeid for report in reporter.stats.get("passed", [])} if reporter else set()
    selected = {item.nodeid for item in session.items}
    agents = {item.nodeid for item in session.items if item.get_closest_marker("agent_eval")}
    api = selected - agents
    # These are the minimum sizes of the current release suites, not pass-rate targets.
    if (len(api) < 58 or len(agents) < 10 or selected != passed
            or reporter.stats.get("skipped") or reporter.stats.get("xpassed")):
        if reporter:
            reporter.write_line(
                f"Release blocked: API {len(api & passed)}/{len(api)} (min 58), "
                f"Agent {len(agents & passed)}/{len(agents)} (min 10). "
                "Every selected test must pass.", red=True
            )
        return False
    return True


def pytest_sessionfinish(session, exitstatus):
    if (session.config.getoption("--release-gate") and exitstatus == pytest.ExitCode.OK
            and not _check_release_gate(session)):
        session.exitstatus = exitstatus = pytest.ExitCode.TESTS_FAILED
    report_dir = getattr(
        session.config.option,
        "allure_report_dir",
        None
    )
    if not report_dir:
        return

    result_dir = Path(report_dir)
    result_dir.mkdir(parents=True, exist_ok=True)

    properties = {
        "Project": "DrawIOAgent API Automation",
        "Python": platform.python_version(),
        "Pytest": version("pytest"),
        "Operating System": platform.platform(),
        "DrawIOAgent Base URL": session.config.getoption(
            "--base-url"
        ),
        "Group Buy Base URL": session.config.getoption(
            "--group-buy-base-url"
        ),
        "DrawIOAgent Callback Base URL": (
            session.config.getoption("--drawio-callback-base-url")
            or session.config.getoption("--base-url")
        ),
        "Exit Status": exitstatus
    }
    if drawio_sha := getenv("DRAWIO_AGENT_SOURCE_SHA"):
        properties["DrawIOAgent Commit"] = drawio_sha

    content = "\n".join(
        f"{key}={value}"
        for key, value in properties.items()
    )
    (result_dir / "environment.properties").write_text(
        content,
        encoding="utf-8"
    )


@pytest.fixture(scope="session")
def group_buy_base_url(pytestconfig):
    url = pytestconfig.getoption("--group-buy-base-url")
    return url.rstrip("/")


@pytest.fixture(scope="session")
def group_buy_api_client(group_buy_base_url):
    client = ApiClient(
        base_url=group_buy_base_url,
        timeout=5
    )

    yield client
    client.close()


@pytest.fixture(scope="session")
def base_url(pytestconfig):
    url = pytestconfig.getoption("--base-url")
    return url.rstrip("/")


@pytest.fixture(scope="session")
def drawio_callback_base_url(pytestconfig, base_url):
    url = pytestconfig.getoption("--drawio-callback-base-url")
    return (url or base_url).rstrip("/")


@pytest.fixture(scope="session")
def api_client(base_url):
    client = ApiClient(
        base_url=base_url,
        timeout=5
    )

    yield client

    client.close()


@pytest.fixture(scope="session")
def drawio_agent_id(api_client):
    return _query_agent_id(api_client, "drawIoAgent")


@pytest.fixture(scope="session")
def vision_drawio_agent_id(api_client):
    return _query_agent_id(api_client, "visionDrawIoAgent")


@pytest.fixture(scope="session")
def graph_drawio_agent_id(api_client):
    return _query_agent_id(api_client, "drawIoGraphAgent")


def _query_agent_id(api_client, agent_name):
    response = api_client.get(
        "/api/v1/query_ai_agent_config_list"
    )

    assert response.status_code == 200

    result = response.json()
    assert result["code"] == "0000"

    matched_agent = None

    for agent in result["data"]:
        if agent["agentName"] == agent_name:
            matched_agent = agent
            break

    assert matched_agent is not None

    return matched_agent["agentId"]


@pytest.fixture
def no_credit_user_id():
    return (
        f"{NO_CREDIT_USER_PREFIX}-"
        f"{uuid4().hex[:8]}"
    )


@pytest.fixture
def funded_user(api_client):
    user_id = f"pytest-sse-{uuid4().hex}"
    response = api_client.post("/api/v1/credit/purchase_credit_order", json={
        "userId": user_id,
        "orderId": f"{uuid4().int % 10**12:012d}",
        "outTradeNo": f"{uuid4().int % 10**12:012d}",
        "goodsId": GROUP_BUY_GOODS_ID,
        "goodsName": GROUP_BUY_GOODS_NAME,
        "credits": GROUP_BUY_CREDITS,
        "payPrice": 12.9,
        "paidTime": datetime.now().isoformat(timespec="milliseconds"),
    })
    assert response.status_code == 200
    assert response.json()["code"] == "0000"
    return user_id


@pytest.fixture
def request_id():
    return f"pytest-{uuid4().hex}"
