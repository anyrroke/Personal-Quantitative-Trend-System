"""SEC EDGAR adapter: submissions (filings) and XBRL company facts.

* Identity is the 10-digit CIK; the ticker map is only a snapshot valid at retrieval time.
* Every fact keeps accession, form, taxonomy, tag, unit, its own period dates and the
  conservative publication instant (see `publication_time`).
* Requires SEC_USER_AGENT (a descriptive User-Agent with contact email). Without it no
  request is sent. Disabled in config/providers.yaml until verified against the live API.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from pqp.core.config import Settings
from pqp.core.enums import AssetType, ProviderState
from pqp.core.errors import MissingCredentialsError
from pqp.core.financial_metrics import METRICS, tag_index
from pqp.core.fiscal import PeriodKind, classify_duration, fiscal_position, parse_fye
from pqp.core.models import Filing, FinancialFact
from pqp.core.models.pit import CikTicker, XbrlFact
from pqp.market_data.http_client import (
    DEFAULT_MAX_RETRY_WAIT_S,
    JsonHttpClient,
    RateLimiter,
    Sleep,
)
from pqp.market_data.providers.base import (
    Capability,
    CapabilitySpec,
    FetchResult,
    FilingsProvider,
    FilingsRequest,
    FinancialStatementsProvider,
    Latency,
    ProviderDescriptor,
    ProviderHealth,
    RawBatch,
    RawEnvelope,
    StatementsRequest,
    XbrlCompanyFacts,
)
from pqp.market_data.providers.config import RateLimit, RetryPolicy
from pqp.market_data.providers.errors import DataFormatError, ProviderError

CODE = "sec_edgar"
ET = ZoneInfo("America/New_York")
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
SUBMISSIONS_FILE_URL = "https://data.sec.gov/submissions/{name}"
FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"  # path NOT VERIFIED live
# funds and ETFs organised as series of an investment company (VOO, TQQQ, XLF): not in the map
# above; fields cik / seriesId / classId / symbol, no name (checked live 2026-12-20, 28,689 rows)
FUND_TICKERS_URL = "https://www.sec.gov/files/company_tickers_mf.json"
FILING_COLUMNS = ("accessionNumber", "filingDate", "reportDate", "acceptanceDateTime", "form")


def cik10(value: str | int) -> str:
    digits = str(value).strip()
    if digits.upper().startswith("CIK"):
        digits = digits[3:]
    if not digits.isdigit() or len(digits) > 10:
        raise ValueError(f"invalid CIK {value!r}")
    return digits.zfill(10)


def publication_time(accepted_raw: str | None, filed_on: date) -> tuple[datetime | None, datetime]:
    """(accepted_at, published_at), conservative.

    EDGAR acceptance timestamps carry a 'Z' whose meaning cannot be confirmed without live
    data (it may be US Eastern wall time). Both readings are computed and the LATER one is
    used, so data is never treated as public earlier than it could have been. Without an
    acceptance time the filing is assumed public only at the end of its filing date (ET).
    """
    if accepted_raw:
        text = accepted_raw.strip().rstrip("Z")
        try:
            naive = datetime.fromisoformat(text).replace(tzinfo=None)
        except ValueError:
            raise DataFormatError(CODE, f"bad acceptanceDateTime {accepted_raw!r}") from None
        as_utc = naive.replace(tzinfo=UTC)
        # fold=1 is the later reading of a wall time repeated when DST ends (01:00-02:00 ET)
        as_et = max(naive.replace(tzinfo=ET, fold=f).astimezone(UTC) for f in (0, 1))
        accepted = max(as_utc, as_et)
        return accepted, accepted
    end_of_day = datetime.combine(filed_on + timedelta(days=1), datetime.min.time(), ET)
    return None, end_of_day.astimezone(UTC)


def _date(value: Any, what: str) -> date:
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        raise DataFormatError(CODE, f"bad {what} {value!r}") from None


@dataclass(frozen=True, slots=True)
class FilingRow:
    accession_no: str
    form: str
    filed_on: date
    report_date: date | None
    accepted_raw: str | None
    primary_document: str | None
    items: str | None


@dataclass(frozen=True, slots=True)
class Submissions:
    cik: str
    name: str | None
    tickers: tuple[str, ...]
    fiscal_year_end: str | None
    filings: tuple[FilingRow, ...]
    extra_files: tuple[str, ...]
    issues: tuple[str, ...] = ()
    sic: str | None = None  # Standard Industrial Classification code as filed (e.g. "3674")
    sic_description: str | None = None


def _filing_rows(columns: Mapping[str, Any]) -> tuple[list[FilingRow], list[str]]:
    missing = [c for c in FILING_COLUMNS if c not in columns]
    if missing:
        raise DataFormatError(CODE, f"submissions without columns {missing}")
    n = len(columns["accessionNumber"])
    lengths = {c: len(v) for c, v in columns.items() if isinstance(v, list)}
    if any(length != n for length in lengths.values()):
        raise DataFormatError(CODE, f"submissions columns have different lengths {lengths}")
    rows: list[FilingRow] = []
    issues: list[str] = []
    for i in range(n):
        try:
            report = columns["reportDate"][i]
            rows.append(
                FilingRow(
                    accession_no=str(columns["accessionNumber"][i]),
                    form=str(columns["form"][i]),
                    filed_on=_date(columns["filingDate"][i], "filingDate"),
                    report_date=_date(report, "reportDate") if report else None,
                    accepted_raw=columns["acceptanceDateTime"][i] or None,
                    primary_document=(columns.get("primaryDocument") or [None] * n)[i] or None,
                    items=(columns.get("items") or [None] * n)[i] or None,
                )
            )
        except DataFormatError as exc:
            issues.append(f"filing row {i} skipped: {exc}")
    return rows, issues


def parse_submissions(payload: Any, extra_pages: Sequence[Any] = ()) -> Submissions:
    if not isinstance(payload, dict) or "cik" not in payload or "filings" not in payload:
        raise DataFormatError(CODE, "submissions payload without cik / filings")
    recent = payload["filings"].get("recent")
    if not isinstance(recent, dict):
        raise DataFormatError(CODE, "submissions without filings.recent")
    rows, issues = _filing_rows(recent)
    for page in extra_pages:
        if not isinstance(page, dict):
            raise DataFormatError(CODE, "submissions page is not an object")
        more, more_issues = _filing_rows(page)
        rows.extend(more)
        issues.extend(more_issues)
    seen: dict[str, FilingRow] = {}
    for row in rows:
        seen.setdefault(row.accession_no, row)  # pages may overlap: keep one per accession
    files = tuple(str(f["name"]) for f in payload["filings"].get("files", []) if "name" in f)
    return Submissions(
        cik=cik10(payload["cik"]),
        name=payload.get("name"),
        tickers=tuple(payload.get("tickers") or ()),
        fiscal_year_end=payload.get("fiscalYearEnd"),
        filings=tuple(sorted(seen.values(), key=lambda r: (r.filed_on, r.accession_no))),
        extra_files=files,
        issues=tuple(issues),
        sic=str(payload["sic"]) if payload.get("sic") else None,
        sic_description=payload.get("sicDescription") or None,
    )


@dataclass(frozen=True, slots=True)
class FactsParse:
    facts: tuple[XbrlFact, ...]
    issues: tuple[str, ...]
    duplicates: int
    fiscal_year_end: str | None = None
    entity_name: str | None = None
    extra: Mapping[str, Any] = field(default_factory=dict)


def parse_company_facts(
    payload: Any,
    acceptance: Mapping[str, str | None],
    received_at: datetime,
) -> FactsParse:
    """All XBRL facts with lineage. Unknown accession -> conservative date-only publication."""
    if not isinstance(payload, dict) or "facts" not in payload or "cik" not in payload:
        raise DataFormatError(CODE, "companyfacts payload without cik / facts")
    cik = cik10(payload["cik"])
    facts: list[XbrlFact] = []
    issues: list[str] = []
    seen: set[tuple[Any, ...]] = set()
    duplicates = 0
    for taxonomy, tags in payload["facts"].items():
        if not isinstance(tags, dict):
            raise DataFormatError(CODE, f"facts.{taxonomy} is not an object")
        for tag, body in tags.items():
            units = body.get("units") if isinstance(body, dict) else None
            if not isinstance(units, dict):
                issues.append(f"{taxonomy}:{tag} has no units")
                continue
            for unit, entries in units.items():
                for entry in entries:
                    try:
                        key = (
                            taxonomy,
                            tag,
                            unit,
                            entry.get("accn"),
                            entry.get("start"),
                            entry.get("end"),
                            entry.get("val"),
                        )
                        if key in seen:
                            duplicates += 1
                            continue
                        seen.add(key)
                        filed = _date(entry["filed"], "filed")
                        accn = str(entry["accn"])
                        raw_acc = acceptance.get(accn)
                        accepted, published = publication_time(raw_acc, filed)
                        start = entry.get("start")
                        try:  # JSON decimals arrive as Decimal (http_client), never float
                            value = Decimal(str(entry["val"]))
                        except InvalidOperation:
                            raise DataFormatError(
                                CODE, f"non-numeric val {entry['val']!r}"
                            ) from None
                        if not value.is_finite():
                            raise DataFormatError(CODE, f"non-finite val {entry['val']!r}")
                        facts.append(
                            XbrlFact(
                                source=CODE,
                                source_ts=published,
                                received_at=received_at,
                                cik=cik,
                                taxonomy=taxonomy,
                                tag=tag,
                                unit=unit,
                                value=value,
                                period_start=_date(start, "start") if start else None,
                                period_end=_date(entry["end"], "end"),
                                fiscal_year=entry.get("fy"),
                                fiscal_period=entry.get("fp"),
                                form=str(entry["form"]),
                                accession_no=accn,
                                filed_on=filed,
                                frame=entry.get("frame"),
                                accepted_at=accepted,
                                accepted_at_raw=raw_acc,
                                published_at=published,
                                knowledge_time=received_at,
                            )
                        )
                    except (KeyError, TypeError, DataFormatError) as exc:
                        issues.append(f"{taxonomy}:{tag} [{unit}] entry skipped: {exc!r}")
    return FactsParse(
        tuple(facts), tuple(issues), duplicates, entity_name=payload.get("entityName")
    )


class SecEdgarProvider(FilingsProvider, FinancialStatementsProvider):
    descriptor = ProviderDescriptor(
        code=CODE,
        display_name="SEC EDGAR",
        capabilities=(
            CapabilitySpec(
                Capability.FILINGS,
                asset_types=frozenset({AssetType.STOCK}),
                latency=Latency.UNKNOWN,
                notes="submissions API; 10-K/10-Q/8-K...",
            ),
            CapabilitySpec(
                Capability.FINANCIAL_STATEMENTS,
                asset_types=frozenset({AssetType.STOCK}),
                latency=Latency.UNKNOWN,
                notes="XBRL companyfacts; as-reported, point-in-time by filing",
            ),
        ),
        credentials=("sec_user_agent",),
    )

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        limits: Sequence[RateLimit] = (),
        rate_limiter: RateLimiter | None = None,
        retry: RetryPolicy | None = None,
        timeout_s: float = 30.0,
        max_retry_wait_s: float = DEFAULT_MAX_RETRY_WAIT_S,
        clock: Callable[[], datetime] | None = None,
        sleep: Sleep = asyncio.sleep,
        reuse_submissions: timedelta | None = None,
    ) -> None:
        """`rate_limiter` is the provider's shared limiter (ProviderRegistry passes the one of
        its RateLimiterRegistry); `limits` alone gives this instance a private limiter.
        Without `retry` every request is tried once. `reuse_submissions` (off by default, so
        ingestion always re-fetches): one submissions fetch per CIK at a time, reused for that
        long - large filers (JPM: 170k+ filings) page through dozens of files, and one valuation
        needs the list three times (SIC, statements, acceptance times)."""
        super().__init__(settings)
        self._clock = clock or (lambda: datetime.now(UTC))
        self._transport = transport
        self._limiter = rate_limiter or (RateLimiter(limits) if limits else None)
        self._retry = retry
        self._timeout = timeout_s
        self._max_wait = max_retry_wait_s
        self._sleep = sleep
        self._http: JsonHttpClient | None = None
        self._reuse = reuse_submissions
        self._subs: dict[str, tuple[datetime, tuple[Submissions, list[RawEnvelope]]]] = {}
        self._subs_locks: dict[str, asyncio.Lock] = {}

    def now(self) -> datetime:
        return self._clock()

    def _client(self) -> JsonHttpClient:
        """One client per adapter instance (shared limiter, retries inside every request)."""
        agent = self.settings.sec_user_agent
        if not agent:
            raise MissingCredentialsError("SEC EDGAR", ["SEC_USER_AGENT"])
        if self._http is None:
            self._http = JsonHttpClient(
                CODE,
                headers={"User-Agent": agent, "Accept": "application/json"},
                transport=self._transport,
                timeout_s=self._timeout,
                limiter=self._limiter,
                retry=self._retry,
                max_retry_wait_s=self._max_wait,
                clock=self._clock,
                sleep=self._sleep,
            )
        return self._http

    # ---- raw fetches -------------------------------------------------------------------------

    async def fetch_ticker_map(self) -> tuple[tuple[CikTicker, ...], RawEnvelope]:
        payload, raw = await self._client().get_json(TICKERS_URL, "company_tickers")
        if not isinstance(payload, dict):
            raise DataFormatError(CODE, "company_tickers is not an object")
        rows = []
        for item in payload.values():
            try:
                rows.append(
                    CikTicker(
                        source=CODE,
                        source_ts=raw.received_at,
                        received_at=raw.received_at,
                        cik=cik10(item["cik_str"]),
                        ticker=str(item["ticker"]).upper(),
                        title=item.get("title"),
                    )
                )
            except (KeyError, ValueError, TypeError) as exc:
                raise DataFormatError(CODE, f"company_tickers row {item!r}: {exc}") from None
        return tuple(rows), raw

    async def fetch_fund_tickers(self) -> tuple[tuple[CikTicker, ...], RawEnvelope]:
        """Fund / ETF share-class symbols (no names: title None)."""
        payload, raw = await self._client().get_json(FUND_TICKERS_URL, "company_tickers_mf")
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise DataFormatError(CODE, "company_tickers_mf has no data list")
        fields = payload.get("fields") or []
        try:
            i_cik, i_sym = fields.index("cik"), fields.index("symbol")
        except ValueError:
            raise DataFormatError(CODE, f"company_tickers_mf fields {fields!r}") from None
        rows = []
        for item in payload["data"]:
            try:
                sym = str(item[i_sym]).upper().strip()
                if not sym:
                    continue
                rows.append(CikTicker(source=CODE, source_ts=raw.received_at,
                                      received_at=raw.received_at, cik=cik10(item[i_cik]),
                                      ticker=sym, title=None))  # fmt: skip
            except (IndexError, ValueError, TypeError) as exc:
                raise DataFormatError(CODE, f"company_tickers_mf row {item!r}: {exc}") from None
        return tuple(rows), raw

    async def fetch_submissions(self, cik: str) -> tuple[Submissions, list[RawEnvelope]]:
        if self._reuse is None:
            return await self._fetch_submissions(cik)
        key = cik10(cik)
        async with self._subs_locks.setdefault(key, asyncio.Lock()):
            hit = self._subs.get(key)
            if hit is not None and self._clock() - hit[0] < self._reuse:
                return hit[1]
            result = await self._fetch_submissions(cik)
            self._subs[key] = (self._clock(), result)
            return result

    async def _fetch_submissions(self, cik: str) -> tuple[Submissions, list[RawEnvelope]]:
        client = self._client()
        payload, raw = await client.get_json(SUBMISSIONS_URL.format(cik=cik10(cik)), "submissions")
        raws = [raw]
        first = parse_submissions(payload)
        pages = []
        for name in first.extra_files:
            page, page_raw = await client.get_json(
                SUBMISSIONS_FILE_URL.format(name=name), "submissions_page"
            )
            pages.append(page)
            raws.append(page_raw)
        return (parse_submissions(payload, pages) if pages else first), raws

    async def fetch_company_facts(self, cik: str) -> FetchResult[XbrlFact]:
        """Facts with acceptance times joined from the submissions of the same CIK."""
        subs, sub_raws = await self.fetch_submissions(cik)
        return await self._company_facts(cik, subs, sub_raws)

    async def fetch_xbrl_company(self, cik: str) -> XbrlCompanyFacts:
        """XbrlFactsSource contract: submissions (all pages) + company facts of one CIK, each
        endpoint requested once. Any failed request raises - there is no partial result."""
        subs, sub_raws = await self.fetch_submissions(cik)
        facts = await self._company_facts(cik, subs, sub_raws)
        return XbrlCompanyFacts(subs.cik, subs.name, subs.fiscal_year_end, facts)

    async def _company_facts(
        self, cik: str, subs: Submissions, sub_raws: list[RawEnvelope]
    ) -> FetchResult[XbrlFact]:
        acceptance = {f.accession_no: f.accepted_raw for f in subs.filings}
        payload, raw = await self._client().get_json(
            FACTS_URL.format(cik=cik10(cik)), "companyfacts"
        )
        parsed = parse_company_facts(payload, acceptance, raw.received_at)
        unavailable = [*subs.issues, *parsed.issues]
        no_acceptance = {f.accession_no for f in parsed.facts if f.accepted_at is None}
        unavailable.extend(
            f"{a}: no acceptance time, date-only publication assumed" for a in sorted(no_acceptance)
        )
        batches = [RawBatch[XbrlFact](raw=r, records=()) for r in sub_raws]
        batches.append(RawBatch[XbrlFact](raw=raw, records=parsed.facts))
        return FetchResult[XbrlFact](batches=tuple(batches), unavailable=tuple(unavailable))

    # ---- contract capabilities ------------------------------------------------------------------

    async def fetch_filings(self, request: FilingsRequest) -> FetchResult[Filing]:
        subs, raws = await self.fetch_submissions(request.symbol.vendor_symbol)
        wanted = set(request.form_types)
        records = []
        for row in subs.filings:
            base_form = row.form.removesuffix("/A")
            if wanted and row.form not in wanted and base_form not in wanted:
                continue
            if request.since and row.filed_on < request.since:
                continue
            accepted, published = publication_time(row.accepted_raw, row.filed_on)
            records.append(
                Filing(
                    source=CODE,
                    source_ts=published,
                    received_at=raws[0].received_at,
                    instrument_id=request.symbol.instrument_id,
                    accession_no=row.accession_no,
                    form_type=row.form,
                    filed_at=datetime.combine(row.filed_on, datetime.min.time(), ET).astimezone(
                        UTC
                    ),
                    accepted_at=accepted,
                    period_of_report=row.report_date,
                    published_at=published,
                    knowledge_time=raws[0].received_at,
                    details={
                        "cik": subs.cik,
                        "is_amendment": row.form.endswith("/A"),
                        "accepted_at_raw": row.accepted_raw,
                        "items": row.items,
                        "primary_document": row.primary_document,
                        "fiscal_year_end": subs.fiscal_year_end,
                    },
                )
            )
        batches = [RawBatch[Filing](raw=raws[0], records=tuple(records))]
        batches += [RawBatch[Filing](raw=r, records=()) for r in raws[1:]]
        return FetchResult[Filing](batches=tuple(batches), unavailable=subs.issues)

    async def fetch_statements(self, request: StatementsRequest) -> FetchResult[FinancialFact]:
        """Directly reported values of the standard metrics (no derivation here): quarters,
        fiscal years and instants. Year-to-date cumulative values are left to the
        normalization layer, which keeps them as their own period kind."""
        cik = request.symbol.vendor_symbol
        subs, _ = await self.fetch_submissions(cik)
        fye = parse_fye(subs.fiscal_year_end)
        result = await self.fetch_company_facts(cik)
        if fye is None:
            return FetchResult[FinancialFact](
                batches=(),
                unavailable=(*result.unavailable, "fiscal year end unknown"),
            )
        index = tag_index()
        chosen: dict[tuple[str, str, PeriodKind, date | None, date], tuple[int, XbrlFact]] = {}
        for fact in result.records:
            hit = index.get((fact.taxonomy, fact.tag))
            if hit is None:
                continue
            metric, priority = hit
            kind = classify_duration(fact.period_start, fact.period_end)
            if kind not in (PeriodKind.QUARTER, PeriodKind.ANNUAL, PeriodKind.INSTANT):
                continue
            if not request.quarterly and kind is PeriodKind.QUARTER:
                continue
            if METRICS[metric].statement not in request.statements:
                continue
            if request.since and fact.period_end < request.since:
                continue
            key = (fact.accession_no, metric, kind, fact.period_start, fact.period_end)
            if key not in chosen or priority < chosen[key][0]:
                chosen[key] = (priority, fact)
        records = []
        for (_, metric, kind, _, _), (_, fact) in sorted(chosen.items(), key=lambda kv: str(kv[0])):
            pos = fiscal_position(fact.period_end, fye)
            period = "FY" if kind is PeriodKind.ANNUAL else f"Q{pos.quarter}"
            records.append(
                FinancialFact(
                    source=CODE,
                    source_ts=fact.published_at,
                    received_at=fact.received_at,
                    instrument_id=request.symbol.instrument_id,
                    statement=METRICS[metric].statement,
                    metric=metric,
                    vendor_metric=f"{fact.taxonomy}:{fact.tag}",
                    fiscal_year=pos.fiscal_year,
                    fiscal_period=period,
                    period_start=fact.period_start,
                    period_end=fact.period_end,
                    value=fact.value,
                    unit=fact.unit[:32],
                    published_at=fact.published_at,
                    knowledge_time=fact.knowledge_time,
                )
            )
        facts_raw = result.batches[-1].raw
        return FetchResult[FinancialFact](
            batches=(RawBatch[FinancialFact](raw=facts_raw, records=tuple(records)),),
            unavailable=result.unavailable,
        )

    async def verify(self) -> ProviderHealth:
        """Real minimal call (submissions of one CIK). Without SEC_USER_AGENT nothing is sent."""
        checked_at = self.now()
        if not self.settings.sec_user_agent:
            return ProviderHealth(
                source=CODE,
                checked_at=checked_at,
                state=ProviderState.MISSING_CREDENTIALS,
                message="SEC_USER_AGENT is not configured",
            )
        started = time.monotonic()
        states: dict[Capability, ProviderState] = {}
        details: dict[str, Any] = {}
        try:
            subs, _ = await self.fetch_submissions("0000320193")
            ok = bool(subs.filings)
            states[Capability.FILINGS] = ProviderState.OK if ok else ProviderState.ERROR
            details["filings"] = len(subs.filings)
            facts = await self.fetch_company_facts("0000320193")
            states[Capability.FINANCIAL_STATEMENTS] = (
                ProviderState.OK if facts.records else ProviderState.ERROR
            )
            details["facts"] = len(facts.records)
        except ProviderError as exc:
            for cap in (Capability.FILINGS, Capability.FINANCIAL_STATEMENTS):
                states.setdefault(cap, exc.state)
            details["error"] = str(exc)
        overall = (
            ProviderState.OK
            if states and all(s is ProviderState.OK for s in states.values())
            else next(
                (s for s in states.values() if s is not ProviderState.OK), ProviderState.ERROR
            )
        )
        return ProviderHealth(
            source=CODE,
            checked_at=checked_at,
            state=overall,
            capabilities=states,
            latency_ms=round((time.monotonic() - started) * 1000)
            if overall is ProviderState.OK
            else None,
            message=None if overall is ProviderState.OK else str(details)[:500],
            details=details,
        )


__all__ = [
    "CODE",
    "SecEdgarProvider",
    "cik10",
    "parse_company_facts",
    "parse_submissions",
    "publication_time",
]
