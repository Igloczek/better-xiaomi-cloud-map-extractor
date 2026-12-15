import json
from abc import ABC
from typing import Self, Any

from .vacuum_base import BaseXiaomiCloudVacuum, VacuumConfig
from ...utils.dict_operations import path_extractor


class BaseInterimFileVacuum(BaseXiaomiCloudVacuum, ABC):
    last_used_url: str | None = None

    def __init__(self: Self, vacuum_config: VacuumConfig) -> None:
        super().__init__(vacuum_config)
        self.last_used_url = None

    def _map_url_health_detail(self: Self) -> dict[str, Any]:
        """Vendor-specific redacted detail merged into `map_url`."""
        return {}

    async def get_standard_map_url(self: Self, map_name: str) -> tuple[str | None, Any]:
        """The map URL from `get_interim_file_url`, with the API response (for its error code)."""
        url = self._client.get_api_url(self._server) + '/v2/home/get_interim_file_url'
        self.last_used_url = url
        params = {
            "data": f'{{"obj_name":"{self._user_id}/{self._device_id}/{map_name}"}}'
        }
        api_response = await self._call_api(url, params)
        return path_extractor(api_response, "result.url"), api_response

    async def get_map_url(self: Self, map_name: str) -> str | None:
        signed, api_response = await self.get_standard_map_url(map_name)
        if signed is not None:
            self._record_health(
                "map_url", "ok", "ok",
                {"endpoint": "get_interim_file_url", "used_fallback": False, **self._map_url_health_detail()},
            )
            return signed
        fallback = await self.get_fallback_map_url(map_name)
        if fallback is not None:
            self._record_health(
                "map_url", "degraded", "fallback_endpoint",
                {"endpoint": "get_interim_file_url_pro", "used_fallback": True, **self._map_url_health_detail()},
            )
            return fallback
        self._record_health(
            "map_url",
            "failed",
            "no_url",
            {
                "endpoint": "get_interim_file_url_pro",
                "used_fallback": True,
                "api_code": self._api_error_code(api_response),
                **self._map_url_health_detail(),
            },
        )
        return None

    async def get_fallback_map_url(self: Self, map_name: str, obj_name: str | None = None) -> str | None:
        url = self._client.get_api_url(self._server) + '/v2/home/get_interim_file_url_pro'
        self.last_used_url = url
        params = {
            "data": json.dumps({"obj_name": obj_name or f"{self._user_id}/{self._device_id}/{map_name}"},
                               separators=(",", ":"))
        }
        api_response = await self._call_api(url, params)
        return path_extractor(api_response, "result.url")

    def additional_data(self: Self) -> dict[str, Any]:
        super_data = super().additional_data()
        return {**super_data, "last_used_url": self.last_used_url}
