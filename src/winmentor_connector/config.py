from dataclasses import dataclass
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from .errors import ConnectorError
from .models import OPERATIONS, PARTNER_ID_FIELDS, WRITES
from .validation import fields, identifier, integer, loads, text


def endpoint(value):
    if not isinstance(value, str) or any(c.isspace() or ord(c) < 32 for c in value):
        raise ConnectorError("INVALID_ENDPOINT")
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError:
        raise ConnectorError("INVALID_ENDPOINT") from None
    if (
        url.scheme != "https"
        or not url.hostname
        or url.username
        or url.password
        or url.query
        or url.fragment
    ):
        raise ConnectorError("HTTPS_REQUIRED")
    if url.path not in ("", "/") or (port is not None and not 1 <= port <= 65535):
        raise ConnectorError("INVALID_ENDPOINT")
    return value.rstrip("/")


def names(value, empty=False):
    if not isinstance(value, list) or (not value and not empty) or len(value) != len(set(value)):
        raise ConnectorError("INVALID_CONFIG")
    return frozenset(identifier(x) for x in value)


@dataclass(frozen=True)
class Company:
    id: str
    directory: str
    operator: str
    password_secret: str
    operations: frozenset[str]
    periods: frozenset[str]
    allow_replacements: bool
    warehouses: frozenset[str]
    accounting_types: frozenset[str]
    rolling_months: int = 0
    # How imports name the supplier: CodExtern, or CodFiscal for companies whose partners have no
    # external code (CodExtern). With CodFiscal the payload's code is matched with or without RO.
    partner_id: str = "CodExtern"

    def period_allowed(self, year, month, today=None):
        """A fixed period, or the current month and the rolling_months - 1 before it."""
        if f"{year:04}-{month:02}" in self.periods:
            return True
        today = today or date.today()
        age = (today.year * 12 + today.month) - (year * 12 + month)
        return 0 <= age < self.rolling_months


@dataclass(frozen=True)
class Integration:
    id: str
    companies: frozenset[str]
    operations: frozenset[str]
    endpoint: str | None
    token_secret: str | None


@dataclass(frozen=True)
class Config:
    installation: str
    customer: str
    state_dir: Path
    mode: str
    winmentor_dir: Path | None
    vendor_sha256: str | None
    timeout_seconds: int
    companies: dict[str, Company]
    integrations: dict[str, Integration]
    # WinMENTOR's DATA folder, one subfolder per company, read only for balances per account.
    data_dir: Path | None = None

    @classmethod
    def load(cls, path):
        try:
            return cls.parse(loads(Path(path).read_bytes()))
        except ConnectorError:
            raise
        except (OSError, TypeError, KeyError, ValueError):
            raise ConnectorError("INVALID_CONFIG") from None

    @classmethod
    def parse(cls, raw):
        fields(
            raw,
            {
                "version",
                "installation",
                "customer",
                "state_dir",
                "mode",
                "companies",
                "integrations",
            },
            {"winmentor_dir", "vendor_sha256", "timeout_seconds", "winmentor_data_dir"},
        )
        integer(raw["version"], 1, 1)
        mode = raw["mode"]
        if mode not in ("mock", "docimp"):
            raise ConnectorError("INVALID_MODE")
        state = Path(raw["state_dir"])
        if not state.is_absolute():
            raise ConnectorError("ABSOLUTE_STATE_PATH_REQUIRED")
        vendor_dir, vendor_hash = None, None
        if mode == "docimp":
            vendor_dir = Path(raw.get("winmentor_dir", ""))
            vendor_hash = raw.get("vendor_sha256", "")
            if (
                not vendor_dir.is_absolute()
                or len(vendor_hash) != 64
                or any(c not in "0123456789abcdef" for c in vendor_hash)
            ):
                raise ConnectorError("VENDOR_PIN_REQUIRED")
        data_dir = None
        if mode == "docimp":
            # By default the DATA folder next to DocImpServer's, as WinMENTOR installs them.
            data_dir = Path(raw.get("winmentor_data_dir") or vendor_dir.parent / "DATA")
            if not data_dir.is_absolute():
                raise ConnectorError("INVALID_CONFIG")
        elif "winmentor_data_dir" in raw:
            raise ConnectorError("INVALID_CONFIG")
        companies = {}
        if not isinstance(raw["companies"], list) or not raw["companies"]:
            raise ConnectorError("INVALID_CONFIG")
        for item in raw["companies"]:
            fields(
                item,
                {
                    "id",
                    "directory",
                    "operator",
                    "password_secret",
                    "operations",
                    "periods",
                    "warehouses",
                },
                {"allow_replacements", "rolling_months", "accounting_types", "partner_id"},
            )
            cid = identifier(item["id"])
            directory = identifier(item["directory"])
            ops = names(item["operations"])
            periods = names(item["periods"])
            if not ops <= OPERATIONS or cid in companies:
                raise ConnectorError("INVALID_CONFIG")
            for period in periods:
                try:
                    year, month = period.split("-")
                    if f"{int(year):04}-{int(month):02}" != period:
                        raise ValueError()
                    integer(int(year), 2000, 2100)
                    integer(int(month), 1, 12)
                except ValueError:
                    raise ConnectorError("INVALID_PERIOD") from None
            if type(item.get("allow_replacements", False)) is not bool:
                raise ConnectorError("INVALID_CONFIG")
            rolling = integer(item.get("rolling_months", 0), 0, 3)
            partner_id = item.get("partner_id", "CodExtern")
            if partner_id not in PARTNER_ID_FIELDS:
                raise ConnectorError("INVALID_CONFIG")
            companies[cid] = Company(
                cid,
                directory,
                text(item["operator"], limit=40),
                identifier(item["password_secret"]),
                ops,
                periods,
                item.get("allow_replacements", False),
                names(item["warehouses"]),
                # Empty: lines carry no accounting type and WinMENTOR takes the article's own.
                names(item.get("accounting_types", []), empty=True),
                rolling,
                partner_id,
            )
        if len({c.directory.casefold() for c in companies.values()}) != len(companies):
            raise ConnectorError("DUPLICATE_COMPANY_MAPPING")
        integrations = {}
        if not isinstance(raw["integrations"], list) or not raw["integrations"]:
            raise ConnectorError("INVALID_CONFIG")
        for item in raw["integrations"]:
            fields(item, {"id", "companies", "operations"}, {"endpoint", "token_secret"})
            iid = identifier(item["id"])
            permitted, ops = names(item["companies"]), names(item["operations"])
            if iid in integrations or not permitted <= companies.keys() or not ops <= OPERATIONS:
                raise ConnectorError("INVALID_CONFIG")
            remote = endpoint(item["endpoint"]) if "endpoint" in item else None
            secret = identifier(item["token_secret"]) if "token_secret" in item else None
            if bool(remote) != bool(secret) or (mode == "mock" and remote):
                raise ConnectorError("INVALID_TRANSPORT_CONFIG")
            integrations[iid] = Integration(iid, permitted, ops, remote, secret)
        return cls(
            identifier(raw["installation"]),
            identifier(raw["customer"]),
            state,
            mode,
            vendor_dir,
            vendor_hash,
            integer(raw.get("timeout_seconds", 60), 1, 600),
            companies,
            integrations,
            data_dir,
        )

    def authorize(self, integration_id, request, saved=False):
        # saved: a job accepted while its month was allowed stays reachable after the window moves,
        # so an uncertain import can still be settled and the queue does not jam on a month change.
        # integration_id comes from the configured authenticated channel, never from the job.
        integration = self.integrations.get(integration_id)
        company = self.companies.get(request.company)
        if not integration or not company or request.company not in integration.companies:
            raise ConnectorError("FORBIDDEN")
        if (
            request.operation not in integration.operations
            or request.operation not in company.operations
        ):
            raise ConnectorError("FORBIDDEN")
        if not company.period_allowed(request.year, request.month) and not (
            saved and company.rolling_months
        ):
            raise ConnectorError("PERIOD_NOT_AUTHORIZED")
        if request.revision > 1 and not company.allow_replacements:
            raise ConnectorError("REPLACEMENT_NOT_AUTHORIZED")
        # Only a delivery note is replaced or annulled (0.1.11), and only where the supplier is named by
        # fiscal code: the checks find the note in WinMENTOR's tables by that code.
        if not saved and request.revision > 1 and (
            request.operation != "incoming.delivery.import" or company.partner_id != "CodFiscal"
        ):
            raise ConnectorError("REPLACEMENT_NOT_AUTHORIZED")
        if request.operation in WRITES:
            for line in request.payload["lines"]:
                if line["warehouse"] not in company.warehouses or (
                    line["accounting_type"]
                    and line["accounting_type"] not in company.accounting_types
                ):
                    raise ConnectorError("MAPPING_NOT_AUTHORIZED")
        return company
