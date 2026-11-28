from copy import deepcopy

import pytest

from winmentor_connector.config import Config, endpoint
from winmentor_connector.documents import render_incoming
from winmentor_connector.errors import ConnectorError
from winmentor_connector.models import Request
from winmentor_connector.validation import MAX_MESSAGE, loads


@pytest.mark.parametrize(
    "field,value",
    [
        ("number", 0),
        ("number", True),
        ("date", "2026-09-01"),
        ("partner", "1\nOperat=N"),
        ("series", "A;B"),
    ],
)
def test_bad_document(request_data, field, value):
    request_data["payload"][field] = value
    with pytest.raises(ConnectorError):
        Request.parse(request_data)


@pytest.mark.parametrize(
    "value", [1.25, "NaN", "Infinity", "-1", "1,25", "1e10", True, "01", "0.0000001"]
)
def test_financial_values_are_decimal_strings(request_data, value):
    request_data["payload"]["lines"][0]["quantity"] = value
    with pytest.raises(ConnectorError):
        Request.parse(request_data)


def test_normalizes_equivalent_amounts(request_data):
    a = Request.parse(request_data)
    request_data["payload"]["lines"][0]["quantity"] = "0.5"
    request_data["payload"]["lines"][0]["price"] = "50"
    b = Request.parse(request_data)
    assert a.fingerprint == b.fingerprint


@pytest.mark.parametrize(
    "operation",
    [
        "payment.import",
        "receipt.import",
        "remat.import",
        "incoming.linked_invoice.import",
        "LogOn",
        "shell",
        "sql",
    ],
)
def test_unproven_or_arbitrary_operations_blocked(request_data, operation):
    request_data["operation"] = operation
    with pytest.raises(ConnectorError, match="CAPABILITY_UNAVAILABLE"):
        Request.parse(request_data)


@pytest.mark.parametrize(
    "extra",
    [
        {"currency": "Euro"},
        {"raw_ini": "[InfoPachet]"},
        {"file": "C:\\other"},
        {"linked_delivery": 1},
    ],
)
def test_payload_cannot_expand_com_surface(request_data, extra):
    request_data["payload"].update(extra)
    with pytest.raises(ConnectorError):
        Request.parse(request_data)


def test_identity_not_accepted_from_job(request_data):
    request_data["integration"] = "admin"
    with pytest.raises(ConnectorError):
        Request.parse(request_data)


@pytest.mark.parametrize("data", ['{"a":1,"a":2}', '{"x":NaN}', b"\xff", "[" * 2000])
def test_ambiguous_json_rejected(data):
    with pytest.raises(ConnectorError):
        loads(data)


def test_size_limit():
    with pytest.raises(ConnectorError, match="MESSAGE_TOO_LARGE"):
        loads(b" " * (MAX_MESSAGE + 1))


@pytest.mark.parametrize(
    "url",
    [
        "http://server",
        "https://user:password@server",
        "https://server/?a=b",
        "https://server/#x",
        "https://server/other",
        "https://server:99999",
        "https://server\r\nX:evil",
    ],
)
def test_endpoint_cannot_disable_tls_or_add_credentials(url):
    with pytest.raises(ConnectorError):
        endpoint(url)


def test_cross_company_and_operation_denied(config, job):
    with pytest.raises(ConnectorError, match="FORBIDDEN"):
        config.authorize("other", job)
    data = job.wire()
    data["company"] = "another-company"
    with pytest.raises(ConnectorError, match="FORBIDDEN"):
        config.authorize("erp-demo", Request.parse(data))


def test_mapping_and_period_boundaries(config, request_data):
    request_data["payload"]["lines"][0]["warehouse"] = "OTHER"
    with pytest.raises(ConnectorError, match="MAPPING_NOT_AUTHORIZED"):
        config.authorize("erp-demo", Request.parse(request_data))
    read = {
        "version": 1,
        "request_id": "read",
        "company": "testdev",
        "year": 2026,
        "month": 9,
        "operation": "catalogs.read",
        "payload": {},
    }
    with pytest.raises(ConnectorError, match="PERIOD_NOT_AUTHORIZED"):
        config.authorize("erp-demo", Request.parse(read))


def test_duplicate_company_mapping_rejected(config_data):
    second = deepcopy(config_data["companies"][0])
    second.update(id="second", directory="testdev")
    config_data["companies"].append(second)
    with pytest.raises(ConnectorError, match="DUPLICATE_COMPANY_MAPPING"):
        Config.parse(config_data)


def test_mock_cannot_connect_to_real_service(config_data):
    config_data["integrations"][0].update(endpoint="https://example.com", token_secret="token")
    with pytest.raises(ConnectorError, match="INVALID_TRANSPORT_CONFIG"):
        Config.parse(config_data)


def test_renderer_uses_proven_aviz_selector(job):
    lines = render_incoming(job, "TEST_OPERATOR")
    assert "TipDocument=FACTURA INTRARE" in lines
    assert "TipDocImpus=3" in lines
    assert "Operatie=A" in lines
    assert "Item_1=TST-MAT4;T;0.5;50;TST;;;;;;" in lines
    assert "Item_1_TipContabil=MDEP" in lines


@pytest.mark.parametrize("value", ["\ud800", "\udfff", "text\ud812tail"])
def test_unpaired_unicode_surrogates_are_rejected(request_data, value):
    request_data["payload"]["notes"] = value
    with pytest.raises(ConnectorError, match="INVALID_REQUEST"):
        Request.parse(request_data)
