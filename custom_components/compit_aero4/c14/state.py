"""Transport-independent AERO 4 state with per-field freshness, no command path."""
from copy import deepcopy
from .decode import REPORT_LAYOUT_AERO4, STATE_FIELDS, check_report_layout, decode, device_model
from .protocol import Frame


PARAMETER_CACHE_NS = 1_200_000_000_000


class Aero4State:
    def __init__(self, *, stale_after_ns: int, report_layout: str = REPORT_LAYOUT_AERO4):
        if type(stale_after_ns) is not int or stale_after_ns <= 0:
            raise ValueError("stale_after_ns must be a positive integer")
        self.stale_after_ns = stale_after_ns
        self.report_layout = check_report_layout(report_layout)
        self.reset()

    def reset(self):
        """Connection reset: await new data rather than revive a cache."""
        self._fields = {}
        self._coarse_temperatures = {}
        self.last_frame_observed_ns = None
        self.last_aero_observed_ns = None

    def update(self, frame: Frame):
        data = decode(frame, report_layout=self.report_layout)
        if not data["valid"]:
            return False
        observed = frame.last_observed_ns
        if type(observed) is not int or observed < 0:
            raise ValueError("State updates require nonnegative observed timestamps")
        if self.last_frame_observed_ns is not None and observed < self.last_frame_observed_ns:
            raise ValueError("Timestamp moved backwards; reset state for a new session")
        self.last_frame_observed_ns = observed
        if data["role"] in ("aero_reported_state", "aero_secondary_report"):
            self.last_aero_observed_ns = observed
        for name, value in data["values"].items():
            target = self._fields
            if (self.report_layout == REPORT_LAYOUT_AERO4 and frame.key == "E4/21/63"
                    and name in ("exhaust_temperature", "extract_temperature")):
                target = self._coarse_temperatures
            target[name] = {"value": value, "observed_ns": observed,
                "source_key": frame.key, "source_offset": frame.offset,
                **deepcopy(data["quality"][name])}
        return True

    def snapshot(self, now_ns: int):
        if type(now_ns) is not int or now_ns < 0:
            raise ValueError("now_ns must be a nonnegative integer")
        if self.last_frame_observed_ns is not None and now_ns < self.last_frame_observed_ns:
            raise ValueError("Snapshot time precedes received data")

        def online(stamp, threshold=None):
            return stamp is not None and now_ns - stamp <= (threshold or self.stale_after_ns)

        def field(info, *, parameter=False):
            if info is None:
                return {"value": None, "status": "unknown", "observed_ns": None}
            result = deepcopy(info)
            result["value_status"] = info["status"]
            result["age_seconds"] = (now_ns - info["observed_ns"]) / 1e9
            
            
            if not online(info["observed_ns"], max(self.stale_after_ns, PARAMETER_CACHE_NS) if parameter else None):
                result["value"] = None
                result["status"] = "unavailable"
            elif info["value"] is None:
                result["status"] = "unknown"
            return result

        fields = {name: field(self._fields.get(name), parameter=(name.startswith('parameter_') or
                    name in ('bypass_readback','boost_readback','ventilation_mode_readback'))) for name in STATE_FIELDS}
        for name, info in self._coarse_temperatures.items():
            if fields[name]["status"] == "known":
                continue
            fallback = field(info)
            if fallback["status"] == "known" or name not in self._fields:
                fields[name] = fallback
        
        
        if fields['room_humidity_precise']['status'] == 'known':
            fields['room_humidity'] = deepcopy(fields['room_humidity_precise'])
        return {"device": device_model(self.report_layout), "at_elapsed_ns": now_ns,
                "stale_after_seconds": self.stale_after_ns / 1e9,
                "parameter_stale_after_seconds": max(self.stale_after_ns, PARAMETER_CACHE_NS) / 1e9,
                "bus_online": online(self.last_frame_observed_ns),
                "aero_online": online(self.last_aero_observed_ns),
                "last_frame_observed_ns": self.last_frame_observed_ns,
                "last_aero_observed_ns": self.last_aero_observed_ns,
                "fields": fields}
