"""V3 on-wire enrollment, telemetry and command contracts."""
from __future__ import annotations

import re
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from vylkor_mcp.categories import APPLIANCE_ALIASES

DeviceId = Annotated[str, Field(pattern=r"^IOT-[0-9a-f]{32}$")]
PacketId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{8,120}$")]
Bridge = Literal["wifi", "ir", "browser"]
Kind = Literal["RUN_DIAGNOSTICS", "SOFT_RESET", "POWER_CYCLE", "IR_POWER_TOGGLE", "IR_SET_TEMP", "IR_SET_MODE", "IR_SET_FAN_SPEED"]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False, str_strip_whitespace=True)


class Enrollment(Contract):
    appliance: str = Field(min_length=1, max_length=50)
    brand: str = Field(min_length=1, max_length=64)
    model: str = Field(default="", max_length=80)
    room: str = Field(min_length=1, max_length=80)
    bridgeMode: Bridge
    probe: bool = False
    capabilities: list[Kind] | None = Field(default=None, max_length=7)

    @field_validator("appliance")
    @classmethod
    def normalize_appliance(cls, name: str) -> str:
        if name.casefold() not in APPLIANCE_ALIASES:
            raise ValueError("Select a registered service category.")
        return APPLIANCE_ALIASES[name.casefold()]

    @field_validator("brand", "room", "model")
    @classmethod
    def plain_label(cls, name: str) -> str:
        if re.search(r"[\x00-\x1f\x7f<>]", name):
            raise ValueError("Use a single-line device label.")
        return name


class Readings(Contract):
    ambient_temp_c: float | None = Field(default=None, ge=-100, le=200)
    coil_temp_c: float | None = Field(default=None, ge=-150, le=300)
    compressor_current_a: float | None = Field(default=None, ge=0, le=1000)
    rated_compressor_current_a: float | None = Field(default=None, ge=0.1, le=1000)
    power_cycle_count: int | None = Field(default=None, ge=0, le=2147483647)
    power_watts: float | None = Field(default=None, ge=0, le=200000)
    voltage_v: float | None = Field(default=None, ge=0, le=1000)
    refrigerant_pressure_psi: float | None = Field(default=None, ge=0, le=5000)
    wifi_rssi_dbm: float | None = Field(default=None, ge=-150, le=0)
    fault_codes: list[Annotated[str, Field(pattern=r"^[A-Za-z0-9_.-]{1,40}$")]] | None = Field(default=None, max_length=16)
    uptime_s: float | None = Field(default=None, ge=0, le=1000000000)
    firmware_version: str | None = Field(default=None, pattern=r"^[A-Za-z0-9._+ -]{1,48}$")
    power_state: Literal["on", "off", "standby"] | None = None
    mode: Literal["cool", "cooling", "heat", "dry", "auto", "fan", "off", "idle", "normal"] | None = None
    fan_speed: Literal["low", "medium", "high", "auto"] | None = None
    setpoint_c: float | None = Field(default=None, ge=10, le=40)
    network_online: bool | None = None
    network_rtt_ms: float | None = Field(default=None, ge=0, le=60000)
    filter_life_pct: float | None = Field(default=None, ge=0, le=100)
    local_interlock_ok: bool | None = None

    @model_validator(mode="after")
    def has_measurement(self) -> Self:
        if not self.model_dump(exclude_none=True):
            raise ValueError("Supply a measured reading.")
        if self.fault_codes is not None:
            self.fault_codes = list(dict.fromkeys(c.upper() for c in self.fault_codes))
        return self


class Telemetry(Contract):
    deviceId: DeviceId
    eventId: PacketId
    bootId: PacketId
    measuredAtMs: int = Field(gt=0)
    readings: Readings


class Parameters(Contract):
    temperature_c: int | None = Field(default=None, ge=16, le=30)
    mode: Literal["cool", "dry", "fan", "auto"] | None = None
    fan_speed: Literal["low", "medium", "high", "auto"] | None = None


class CommandRequest(Contract):
    type: Kind
    parameters: Parameters = Field(default_factory=Parameters)
    requestId: PacketId

    @model_validator(mode="after")
    def valid_parameters(self) -> Self:
        required = {"IR_SET_TEMP": {"temperature_c"}, "IR_SET_MODE": {"mode"}, "IR_SET_FAN_SPEED": {"fan_speed"}}
        if set(self.parameters.model_dump(exclude_none=True)) != required.get(self.type, set()):
            raise ValueError("Supply only the parameters for this command.")
        return self


class Ack(Contract):
    bootId: PacketId
    executionId: PacketId
    measuredAtMs: int = Field(gt=0)
    readings: Readings
