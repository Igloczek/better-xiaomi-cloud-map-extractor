import json
from abc import ABC
from typing import Self, Any

from .vacuum_base import BaseXiaomiCloudVacuum, VacuumConfig
from ...utils.dict_operations import path_extractor


class BaseXiaomiCloudVacuumV2(BaseXiaomiCloudVacuum, ABC):
    last_used_url: str | None = None

    def __init__(self: Self, vacuum_config: VacuumConfig) -> None:
        super().__init__(vacuum_config)
        self.last_used_url = None

    def _response_api_code(self: Self, api_response: Any) -> int | None:
        if isinstance(api_response, dict):
            code = api_response.get("code")
            if isinstance(code, int) and not isinstance(code, bool):
                return code
        last_err = getattr(self._connector, "last_api_error", None)
        if isinstance(last_err, dict):
            code = last_err.get("api_code")
            if isinstance(code, int) and not isinstance(code, bool):
                return code
        return None

    async def get_map_url(self: Self, map_name: str) -> str | None:
        url = self._connector.get_api_url(self._server) + '/v2/home/get_interim_file_url'
        self.last_used_url = url
        params = {
            "data": f'{{"obj_name":"{self._user_id}/{self._device_id}/{map_name}"}}'
        }
        api_response = await self._connector.execute_api_call_encrypted(url, params)
        signed = path_extractor(api_response, "result.url")
        if signed is not None:
            self._record_health("map_url", "ok", "ok", {"endpoint": "get_interim_file_url", "used_fallback": False})
            return signed
        fallback = await self.get_fallback_map_url(map_name)
        if fallback is not None:
            self._record_health(
                "map_url", "degraded", "fallback_endpoint", {"endpoint": "get_interim_file_url_pro", "used_fallback": True}
            )
            return fallback
        self._record_health(
            "map_url",
            "failed",
            "no_url",
            {"endpoint": "get_interim_file_url_pro", "used_fallback": True, "api_code": self._response_api_code(api_response)},
        )
        return None

    async def get_fallback_map_url(self: Self, map_name: str, obj_name: str | None = None) -> str | None:
        url = self._connector.get_api_url(self._server) + '/v2/home/get_interim_file_url_pro'
        self.last_used_url = url
        params = {
            "data": json.dumps({"obj_name": obj_name or f"{self._user_id}/{self._device_id}/{map_name}"},
                               separators=(",", ":"))
        }
        api_response = await self._connector.execute_api_call_encrypted(url, params)
        return path_extractor(api_response, "result.url")

    def additional_data(self: Self) -> dict[str, Any]:
        super_data = super().additional_data()
        return {**super_data, "last_used_url": self.last_used_url}
