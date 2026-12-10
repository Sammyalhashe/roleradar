from roleradar.scrapers.ashby import AshbyConnector
from roleradar.scrapers.base import CompanyRef, Connector, ProbeResult, RawPosting
from roleradar.scrapers.builtin import BuiltInConnector
from roleradar.scrapers.generic import GenericConnector
from roleradar.scrapers.greenhouse import GreenhouseConnector
from roleradar.scrapers.hn import HnConnector
from roleradar.scrapers.lever import LeverConnector

_CONNECTORS: dict[str, type[Connector]] = {
    "greenhouse": GreenhouseConnector,
    "ashby": AshbyConnector,
    "lever": LeverConnector,
    "custom": GenericConnector,
    "hn": HnConnector,
    "builtin": BuiltInConnector,
}


def get_connector(ats_type: str) -> Connector:
    """Return the connector for an ats_type (greenhouse|ashby|lever|custom|hn|builtin)."""
    try:
        return _CONNECTORS[ats_type]()
    except KeyError:
        raise ValueError(f"Unknown ats_type: {ats_type!r}") from None


__all__ = ["CompanyRef", "Connector", "ProbeResult", "RawPosting", "get_connector"]
