"""Shared by on-demand and scheduled runs."""
from app.models.report_template import ReportTemplate
from app.reporting.schemas import ReportTemplateRead


def snapshot_of(template: ReportTemplate) -> dict:
    """The copy of the template a run is generated from."""
    return ReportTemplateRead.model_validate(template).model_dump(mode="json")
