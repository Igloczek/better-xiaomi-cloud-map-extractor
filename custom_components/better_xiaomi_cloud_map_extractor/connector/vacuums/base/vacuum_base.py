import asyncio
import logging
from abc import ABC, abstractmethod
from collections.abc import Hashable
from typing import Self, Any

from vacuum_map_parser_base.config.color import ColorsPalette
from vacuum_map_parser_base.config.drawable import Drawable
from vacuum_map_parser_base.config.image_config import ImageConfig
from vacuum_map_parser_base.config.size import Sizes
from vacuum_map_parser_base.config.text import Text
from vacuum_map_parser_base.map_data import MapData
from vacuum_map_parser_base.map_data_parser import MapDataParser

from .model import VacuumConfig, VacuumApi
from ...utils.exceptions import FailedMapDownloadException, FailedMapParseException
from ...xiaomi_cloud.connector import XiaomiCloudConnector

_LOGGER = logging.getLogger(__name__)


class BaseXiaomiCloudVacuum(ABC):
    model: str
    _connector: XiaomiCloudConnector
    _server: str
    _user_id: int
    _device_id: str
    _palette: ColorsPalette
    _drawables: list[Drawable]
    _image_config: ImageConfig
    _sizes: Sizes
    _texts: list[Text]
    # Whether the vacuum answered on the local network at the last should_update_map; None when it
    # was not asked (vendors whose maps and status come only from the cloud).
    lan_reachable: bool | None = None

    def __init__(self: Self, vacuum_config: VacuumConfig) -> None:
        self.model = vacuum_config.model
        self._connector = vacuum_config.connector
        self._server = vacuum_config.server
        self._user_id = vacuum_config.device_info.user_id
        self._device_id = vacuum_config.device_id
        self._palette = vacuum_config.palette
        self._drawables = vacuum_config.drawables
        self._image_config = vacuum_config.image_config
        self._sizes = vacuum_config.sizes
        self._texts = vacuum_config.texts

    @staticmethod
    @abstractmethod
    def vacuum_platform() -> VacuumApi:
        pass

    @property
    @abstractmethod
    def map_archive_extension(self: Self) -> str:
        pass

    async def should_update_map(self: Self) -> bool | None:
        """Whether the vacuum may have a new map: True while it moves, False while it is idle.

        None when the vacuum cannot tell (no status on the local network); the connector then
        downloads less often once the map stops changing.
        """
        return None

    async def map_signal(self: Self) -> Hashable | None:
        """A value read without downloading the map that changes when an idle vacuum's map changes.

        Another map, rooms or no-go zones edited in the Xiaomi Home app while the vacuum stands still.
        Read once a minute while `should_update_map` says the vacuum is idle; None when the vendor has
        no such value or it could not be read, and then the shown map is kept until the vacuum moves.
        Never raises: the map download handles the session and reports failures.
        """
        return None

    @property
    @abstractmethod
    def map_data_parser(self: Self) -> MapDataParser:
        pass

    def decode_and_parse(self: Self, raw_map: bytes) -> MapData:
        # The parser packages raise whatever their decompression or decoding hits (zlib, gzip,
        # struct, an index past the end); each is a map that could not be read.
        try:
            decoded_map = self.map_data_parser.unpack_map(raw_map)
            return self.map_data_parser.parse(decoded_map)
        except FailedMapParseException:
            raise
        except Exception as err:
            _LOGGER.debug("Failed to read the %s map: %r", self.model, err)
            raise FailedMapParseException() from err

    @abstractmethod
    async def get_map_url(self: Self, map_name: str) -> str | None:
        pass

    async def get_map_name(self: Self) -> str | None:
        return "0"

    async def get_map(self: Self) -> tuple[MapData, bytes]:
        _LOGGER.debug("Getting map name...")
        map_name = await self.get_map_name()
        _LOGGER.debug("Got map name: \"%s\".", map_name)
        _LOGGER.debug("Downloading map...")
        raw_map_data = await self.get_raw_map_data(map_name)
        if raw_map_data is None:
            _LOGGER.error("FailedMapDownloadException")
            raise FailedMapDownloadException()
        _LOGGER.debug("Downloaded raw map: \"%d\".", len(raw_map_data))
        _LOGGER.debug("Parsing map...")
        map_data = await asyncio.to_thread(self.decode_and_parse, raw_map_data)
        if map_data is None or map_data.image is None:
            _LOGGER.debug("The %s map parsed to nothing", self.model)
            raise FailedMapParseException()
        _LOGGER.debug("Parsed map: (%d x %d)", map_data.image.dimensions.height, map_data.image.dimensions.width)
        map_data.map_name = map_name
        return map_data, raw_map_data

    async def get_raw_map_data(self: Self, map_name: str | None) -> bytes | None:
        if map_name is None:
            return None
        map_url = await self.get_map_url(map_name)
        return await self._connector.get_raw_map_data(map_url)

    def additional_data(self: Self) -> dict[str, Any]:
        return {}
