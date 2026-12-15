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
from .vacuums.vacuum_xtl import XtlCloudVacuum

_VENDOR_CLASSES: tuple[type[BaseXiaomiCloudVacuum], ...] = (
    RoborockCloudVacuum,
    ViomiCloudVacuum,
    RoidmiCloudVacuum,
    DreameCloudVacuum,
    IjaiCloudVacuum,
    XiaomiCloudVacuum,
    XtlCloudVacuum,
    UnsupportedCloudVacuum,
)

AVAILABLE_VACUUM_PLATFORMS: dict[VacuumApi, type[BaseXiaomiCloudVacuum]] = {
    v.vacuum_platform(): v for v in _VENDOR_CLASSES
}
