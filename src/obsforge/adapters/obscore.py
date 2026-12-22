"""Adapter for retrieving ObsCore records from `lsst.dax.obscore`."""

from collections.abc import Iterator
from typing import override
from uuid import UUID

from lsst.daf.butler import LabeledButlerFactory
from lsst.dax.obscore import ExporterConfig, ObscoreExporter
from lsst.dax.obscore.config import WhereBind

from obsforge.models import ObsCoreUpsert, VisitRegistration

__all__ = [
    "DaxObsCoreAdapter",
    "MissingObsCoreDatasetError",
    "ObsCoreDatasetNotFoundError",
]


class MissingObsCoreDatasetError(ValueError):
    """Raised when a registration has no datasets for ObsCore export."""

    def __init__(self, dataset_type: str) -> None:
        super().__init__(
            f"Registration payload does not include {dataset_type} datasets"
        )
        self.dataset_type = dataset_type


class ObsCoreDatasetNotFoundError(ValueError):
    """Raised when the ObsCore export omits registered dataset UUIDs."""

    def __init__(self, missing_dataset_ids: tuple[UUID, ...]) -> None:
        super().__init__(missing_dataset_ids)
        self.missing_dataset_ids = missing_dataset_ids

    @override
    def __str__(self) -> str:
        return (
            "ObsCore export did not match all registered dataset UUIDs "
            f"({len(self.missing_dataset_ids)} missing)"
        )


class DaxObsCoreAdapter:
    """Retrieve ObsCore records for registered visit datasets."""

    def __init__(
        self,
        *,
        butler_factory: LabeledButlerFactory,
        butler_label: str,
        config: ExporterConfig,
        dataset_type: str,
        access_token: str,
    ) -> None:
        self._butler_factory = butler_factory
        self._butler_label = butler_label
        self._config = config
        self._dataset_type = dataset_type
        self._access_token = access_token

    def iter_visit_records(
        self, registration: VisitRegistration
    ) -> Iterator[ObsCoreUpsert]:
        """Iterate over ObsCore records and require all registered matches."""
        dataset_ids = [
            dataset.id
            for dataset in registration.datasets
            if dataset.dataset_type == self._dataset_type
        ]
        if not dataset_ids:
            raise MissingObsCoreDatasetError(self._dataset_type)

        cfg = self._config.model_copy(deep=True)
        cfg.select_dataset_types([self._dataset_type])
        # Use the globally unique Butler dataset UUID as `obs_id`.
        cfg.dataset_types[self._dataset_type].obs_id_fmt = "{id}"
        # Butler resolves bind names before dimensions in WHERE expressions.
        cfg.dataset_type_constraints = {
            self._dataset_type: [
                WhereBind(
                    where=(
                        "dataset_id IN (:dataset_ids) "
                        "AND instrument = :registered_instrument "
                        "AND visit = :registered_visit"
                    ),
                    bind={
                        "dataset_ids": dataset_ids,
                        "registered_instrument": registration.instrument,
                        "registered_visit": registration.visit,
                    },
                )
            ]
        }

        butler = self._butler_factory.create_butler(
            label=self._butler_label,
            access_token=self._access_token,
        )
        exporter = ObscoreExporter(butler, cfg)
        unmatched = {str(dataset_id): dataset_id for dataset_id in dataset_ids}
        for record in exporter.iter_records():
            upsert = ObsCoreUpsert.model_validate(record)
            unmatched.pop(upsert.obs_id, None)
            yield upsert
        if unmatched:
            raise ObsCoreDatasetNotFoundError(
                tuple(sorted(unmatched.values()))
            )
