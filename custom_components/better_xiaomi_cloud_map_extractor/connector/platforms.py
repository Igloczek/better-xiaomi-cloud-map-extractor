"""Which vendor class downloads and parses the map for each map format (`VacuumApi`)."""

from .vacuums.base.model import VacuumApi
from .vacuums.base.vacuum_base import BaseXiaomiCloudVacuum
from .vacuums.vacuum_dreame import DreameCloudVacuum
from .vacuums.vacuum_roborock import RoborockCloudVacuum
from .vacuums.vacuum_roidmi import RoidmiCloudVacuum
from .vacuums.vacuum_unsupported import UnsupportedCloudVacuum
from .vacuums.vacuum_viomi import ViomiCloudVacuum
from .vacuums.vacuum_ijai import IjaiCloudVacuum
from .vacuums.vacuum_xiaomi import XiaomiCloudVacuum
from .vacuums.vacuum_xiaomi_dreame import XiaomiDreameCloudVacuum, is_xiaomi_dreame

_VENDOR_CLASSES: tuple[type[BaseXiaomiCloudVacuum], ...] = (
    RoborockCloudVacuum,
    ViomiCloudVacuum,
    RoidmiCloudVacuum,
    DreameCloudVacuum,
    IjaiCloudVacuum,
    XiaomiCloudVacuum,
    UnsupportedCloudVacuum,
)

AVAILABLE_VACUUM_PLATFORMS: dict[VacuumApi, type[BaseXiaomiCloudVacuum]] = {
    v.vacuum_platform(): v for v in _VENDOR_CLASSES
}


def vacuum_class(used_api: VacuumApi, model: str) -> type[BaseXiaomiCloudVacuum]:
    """The class for a config entry's map format and model.

    The Dreame-built Xiaomi models keep the Xiaomi map format their entries store (no migration, no
    repair) and are read with the Dreame map protocol (#188).
    """
    if used_api is VacuumApi.XIAOMI and is_xiaomi_dreame(model):
        return XiaomiDreameCloudVacuum
    return AVAILABLE_VACUUM_PLATFORMS.get(used_api, UnsupportedCloudVacuum)
