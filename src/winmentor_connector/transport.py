"""Outbound HTTPS only, fixed paths, no redirects, no server-selected identity."""

import http.client
import ssl
from urllib.parse import quote, urlsplit

from . import __version__
from .errors import ConnectorError
from .local import Vault
from .models import Request
from .validation import MAX_MESSAGE, canonical, fields, identifier, loads


class HTTPSChannel:
    def __init__(self, config, integration):
        if not integration.endpoint or config.mode != "docimp":
            raise ConnectorError("TRANSPORT_NOT_CONFIGURED")
        self.config, self.integration = config, integration
        self.url = urlsplit(integration.endpoint)
        self.path = (
            "/v1/installations/"
            + quote(config.installation, safe="")
            + "/integrations/"
            + quote(integration.id, safe="")
        )

    def exchange(self, suffix, payload):
        if suffix not in {"/poll", "/results", "/rejections"}:
            raise ConnectorError("INVALID_ENDPOINT")
        token = Vault(self.config).get(self.integration.token_secret)
        if not token.isascii() or any(ord(c) < 33 or ord(c) > 126 for c in token):
            raise ConnectorError("INVALID_TOKEN")
        body = canonical(payload).encode()
        if len(body) > MAX_MESSAGE:
            raise ConnectorError("MESSAGE_TOO_LARGE")
        context = ssl.create_default_context()
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.keylog_filename = None
        connection = http.client.HTTPSConnection(
            self.url.hostname, self.url.port or 443, timeout=15, context=context
        )
        try:
            connection.request(
                "POST",
                self.path + suffix,
                body,
                {
                    "Authorization": "Bearer " + token,
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
            )
            response = connection.getresponse()
            if response.status in (401, 403):
                raise ConnectorError("REMOTE_ACCESS_REVOKED")
            if response.status != 200:
                raise ConnectorError("REMOTE_HTTP_ERROR")
            if (
                response.getheader("Content-Type", "").split(";")[0].strip().lower()
                != "application/json"
            ):
                raise ConnectorError("INVALID_RESPONSE_TYPE")
            return loads(response.read(MAX_MESSAGE + 1))
        except ConnectorError:
            raise
        except Exception:
            raise ConnectorError("TRANSPORT_UNAVAILABLE") from None
        finally:
            connection.close()

    def poll(self):
        response = self.exchange(
            "/poll",
            # The installed version, so the server shows what runs here without a remote login.
            {"version": 1, "customer": self.config.customer, "limit": 1, "connector": __version__},
        )
        fields(
            response, {"version", "installation", "customer", "integration", "delivery_id", "job"}
        )
        if (
            response["version"] != 1
            or type(response["version"]) is not int
            or response["installation"] != self.config.installation
            or response["customer"] != self.config.customer
            or response["integration"] != self.integration.id
        ):
            raise ConnectorError("REMOTE_IDENTITY_MISMATCH")
        if response["job"] is None:
            if response["delivery_id"] is not None:
                raise ConnectorError("INVALID_DELIVERY")
            return None
        return identifier(response["delivery_id"]), response["job"]

    def reject(self, delivery_id, code):
        reply = self.exchange(
            "/rejections", {"version": 1, "delivery_id": delivery_id, "code": code}
        )
        if (
            reply != {"accepted": True, "delivery_id": delivery_id}
            or type(reply.get("accepted")) is not bool
        ):
            raise ConnectorError("INVALID_ACKNOWLEDGEMENT")

    def publish(self, view):
        response = self.exchange("/results", view)
        fields(response, {"accepted", "request_id", "company", "result_version"})
        if response != {
            "accepted": True,
            "request_id": view["request_id"],
            "company": view["company"],
            "result_version": view["result_version"],
        }:
            raise ConnectorError("INVALID_ACKNOWLEDGEMENT")
        if type(response["accepted"]) is not bool or type(response["result_version"]) is not int:
            raise ConnectorError("INVALID_ACKNOWLEDGEMENT")


def sync_once(config, journal, channel_factory=HTTPSChannel):
    outcome = {}
    for integration in config.integrations.values():
        if not integration.endpoint:
            continue
        if journal.revoked(integration.id):
            outcome[integration.id] = "REMOTE_ACCESS_REVOKED"
            continue
        channel = channel_factory(config, integration)
        try:
            # Persisted results survive network loss and can be acknowledged more than once.
            for view in journal.outbox(integration.id):
                channel.publish(view)
                journal.acknowledge(view)
            delivery = channel.poll()
            if delivery:
                delivery_id, raw = delivery
                try:
                    request = Request.parse(raw)
                    journal.submit(integration.id, request)
                except ConnectorError as error:
                    if error.code not in {"QUEUE_FULL", "REMOTE_ACCESS_REVOKED"}:
                        channel.reject(delivery_id, error.code)
                    raise
            outcome[integration.id] = "ok"
        except ConnectorError as error:
            if error.code == "REMOTE_ACCESS_REVOKED":
                journal.revoke(integration.id)
            outcome[integration.id] = error.code
    return outcome
