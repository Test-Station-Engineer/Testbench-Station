import time
from typing import override

from context import TestContext

from services import coap_client, mux
from services import controller
from services import load_mach

from frontend import prompt
from write import write

from procedures.test_procedure import TestProcedure, OtaTarget
from tests.load_test import moving_power_check

# Used when the YAML's rgbw block leaves something out
DEFAULT_RGBW_COLORS = [
    {'name': 'red',   'rgbw': 0xFF000000, 'pwm_channel': 0, 'power': 65.0},
    {'name': 'green', 'rgbw': 0x00FF0000, 'pwm_channel': 1, 'power': 65.0},
    {'name': 'blue',  'rgbw': 0x0000FF00, 'pwm_channel': 2, 'power': 65.0},
    {'name': 'white', 'rgbw': 0x000000FF, 'pwm_channel': 3, 'power': 65.0},
]
DEFAULT_RGBW_ALL = {'rgbw': 0xFFFFFFFF, 'power': 22.0, 'max_spread_percent': 20}
DEFAULT_RGBW_SETTINGS = {'cv': 40000, 'cc': 2000, 'cp': 900}


def version_tuple(version: str) -> tuple[int, ...] | None:
    """'2.42.0' -> (2, 42, 0). Returns None if it isn't plain numbers and dots (e.g. '' after a timeout)."""
    try:
        return tuple(int(part) for part in version.strip().split('.'))
    except ValueError:
        return None


def version_ok(found: str, expected: str, mode: str = 'minimum') -> bool:
    if mode == 'exact':
        return found.strip() == expected.strip()
    found_t, expected_t = version_tuple(found), version_tuple(expected)
    if found_t is None or expected_t is None:
        return found.strip() == expected.strip()   # Can't compare numerically, so fall back to an exact match
    length = max(len(found_t), len(expected_t))         # So '2.42' compares like '2.42.0'
    found_t += (0,) * (length - len(found_t))
    expected_t += (0,) * (length - len(expected_t))
    return found_t >= expected_t


class CoreNodeProcedure(TestProcedure):

    def __init__(self, drivers: list[int] = [0]) -> None:
        self.drivers = drivers
        self.mot: int = 100   # Dim the sensor's rising edge should set
        self.vac: int = 0     # Dim the sensor's falling edge should set

    # ─────────────────────────────────────────────
    # Helpers (moved over from functions_mini.py)
    # ─────────────────────────────────────────────
    def actuator(self, driver: int) -> str:
        return f'/drivers/{driver}/actuator'

    def set_on_all_drivers(self, ctx: TestContext, key: str, value) -> bool:
        """Replaces set_power_test / set_voltage_test / set_current_test from functions_mini."""
        return self.settings_on_all_drivers(ctx, 'actuator', {key: value})

    def settings_on_all_drivers(self, ctx: TestContext, resource: str, settings: dict, read_first: bool = False) -> bool:
        """Set several keys of /drivers/N/<resource> with one write + one read.
        read_first=True skips the write when everything is already set."""
        passed = True
        for driver in self.drivers:
            if not coap_client.secure_settings(ctx.ip, f'/drivers/{driver}/{resource}', settings, True, read_first=read_first):
                passed = False
        return passed

    def set_dim(self, ctx: TestContext, dim: int) -> None:
        for driver in self.drivers:
            coap_client.secure_setting(ctx.ip, self.actuator(driver), 'pp', dim)

    def missing_drivers(self, ctx: TestContext) -> list[int]:
        missing = []
        for driver in self.drivers:
            reply = coap_client.get(ctx.ip, f'/drivers/{driver}/version')
            if not isinstance(reply, dict) or not reply.get('version'):
                missing.append(driver)
        return missing

    # ─────────────────────────────────────────────
    # Init (replaces functions_mini.init)
    # ─────────────────────────────────────────────
    def init(self, ctx: TestContext) -> bool:
        cfg = ctx.test_config

        missing = self.missing_drivers(ctx)
        if missing:
            print(f"\033[91mNo answer from driver(s) {missing} through the gateway at {ctx.ip}. "
                  f"Check the driver is plugged in and powered, then run the test again.\033[0m")
            return False

        self.set_dim(ctx, 0)
        mux.set(2, True)

        actuator_settings = {'cluster': 'test_cluster'}
        if 'mini_cp' in cfg: actuator_settings['cp'] = cfg['mini_cp']
        if 'mini_cv' in cfg: actuator_settings['cv'] = cfg['mini_cv']
        if 'mini_cc' in cfg: actuator_settings['cc'] = cfg['mini_cc']
        self.settings_on_all_drivers(ctx, 'actuator', actuator_settings)
        self.settings_on_all_drivers(ctx, 'sensor', {'cluster': 'test_cluster'})
        self.settings_on_all_drivers(ctx, 'wallswitch', {'cluster': 'test_cluster'})
        print("Core Node initialized")
        return True

    # ─────────────────────────────────────────────
    # Version check (replaces functions_mini.get_board_version)
    # ─────────────────────────────────────────────
    def version_test(self, ctx: TestContext) -> bool:
        """Checks gateway/driver firmware against the YAML.
        version_match: 'minimum' (default) passes when the node is on that version or newer;
        'exact' only passes on that exact version. gateway_version_match / driver_version_match override it per part."""
        cfg = ctx.test_config
        passed = True
        checks = [('gateway_version', '/version'), ('driver_version', '/drivers/0/version')]
        for cfg_key, resource in checks:
            if cfg_key not in cfg:
                print(f"No {cfg_key} in config file, skipping that check.")
                continue
            expected = str(cfg[cfg_key])
            mode = str(cfg.get(f'{cfg_key}_match', cfg.get('version_match', 'minimum'))).lower()
            found = str(coap_client.getValue(ctx.ip, resource, 'version'))
            if version_ok(found, expected, mode):
                print(f"{cfg_key} {found} OK ({mode} {expected})")
            else:
                rule = "at least" if mode == 'minimum' else "exactly"
                print(f"\033[3;91m{cfg_key} is {found}, expected {rule} {expected}\033[3;0m")
                passed = False
        return passed

    # ─────────────────────────────────────────────
    # Load test hooks
    # ─────────────────────────────────────────────
    @override
    def before_load_sequence(self, ctx, test_loads): pass

    @override
    def set_relays(self, channel):
        controller.setRelays('output2')  # Core Node's single output is wired to output2 on the station

    @override
    def before_load_relays(self, ctx, test_load: dict):
        """Apply this load step's Core Node settings (power/voltage/current/dim) before the load turns on."""

        controller.setContOutput(True)  # Core Node: measure continuous output for load tests
        driver_settings = {}

        if 'mini_cp' in test_load: driver_settings['cp'] = test_load['mini_cp']
        if 'mini_cv' in test_load: driver_settings['cv'] = test_load['mini_cv']
        if 'mini_cc' in test_load: driver_settings['cc'] = test_load['mini_cc']

        if driver_settings: self.settings_on_all_drivers(ctx, 'actuator', driver_settings)

        time.sleep(1.0)
        self.set_dim(ctx, test_load.get('dim', 100))
        time.sleep(0.5)

    @override
    def before_load_output_on(self, ctx, test_load: dict, step): pass
    @override
    def before_load_output_off(self, ctx, test_load: dict, step): pass
    @override
    def after_load_sequence(self, ctx): pass

    # ─────────────────────────────────────────────
    # Sensor test hooks
    # ─────────────────────────────────────────────
    @override
    def before_sensor_test(self, ctx):
        self.settings_on_all_drivers(ctx, 'policy', {
            'mot': f'F1,0,{self.mot},-1,101;',
            'vac': 'F1,0,101,1,0;',
        }, read_first=True)   # These rarely change between runs, so usually only a read is needed
        self.settings_on_all_drivers(ctx, 'sensor', {
            'type': 'INPUT_LH',
            'eventlh': f'F0,0,{self.mot};',
            'eventhl': f'F0,0,{self.vac};',
            'enable': 'true',
        }, read_first=True)
        self.settings_on_all_drivers(ctx, 'actuator', {'cp': 900}, read_first=True)  # Legacy sensor test forced 900; init usually set it already
        controller.setEnableIn(True)  # Controller v4 + Core Node: set_aux1 does nothing until inputs are enabled

    @override
    def after_sensor_test(self, ctx):
        controller.setEnableIn(False)  # Turn inputs back off once the sensor test is done

    # ─────────────────────────────────────────────
    # Wall switch (PDLine) hooks
    # ─────────────────────────────────────────────
    @override
    def before_pdline_test(self, ctx):
        controller.setEnableIn(False)  # Inputs must be off for the wall switch test (also covers a skipped sensor test)
        print("Drivers:", self.drivers)
        for driver in self.drivers:
            coap_client.secure_setting(ctx.ip, f'/drivers/{driver}/wallswitch', 'enable', 'true')
        time.sleep(3.0)  # 2.9.4+ has a slight delay before enabling
        mux.set(2, True)

    @override
    def after_pdline_test(self, ctx): pass

    @override
    def custom_loads_test(self, ctx, test_loads): pass

    # ─────────────────────────────────────────────
    # OTA firmware upgrade (used by tests/firmware_upgrade_test.py)
    # ─────────────────────────────────────────────
    @override
    def ota_targets(self, ctx) -> list[OtaTarget]:
        targets = [OtaTarget('Gateway', '/ota', '/version', 'mini_node_gateway',
                             timeout_key='seconds_to_wait_for_gateway_upgrade')]  # Gateway first: drivers update through it
        for driver in self.drivers:
            targets.append(OtaTarget(f'Driver {driver}', f'/drivers/{driver}/ota', f'/drivers/{driver}/version', 'mini_node_driver_48V',
                                     timeout_key='seconds_to_wait_for_driver_upgrade'))  # Driver downloads over RS485: much slower
        return targets

    # ─────────────────────────────────────────────
    # RGBW test: each colour on its own PWM channel, then all colours on every channel
    # ─────────────────────────────────────────────
    def measure_pwm_channel(self, label: str, channel: int, min_power: float, hold_seconds: float):
        """Route one PWM output to the load, turn the load on, and measure power (same check as the load test)."""
        controller.setPWMChannel(channel)   # 0 = PWM1 (red) ... 3 = PWM4 (white)
        time.sleep(0.5)
        load_mach.setOutputOn(True)
        result = moving_power_check(
            min_power_thresh=min_power,
            hold_time_seconds=hold_seconds,
            measure_every_seconds=0.25,
            relay=label,
        )
        load_mach.setOutputOn(False)
        return result

    def rgbw_test(self, ctx: TestContext, rgbw_cfg: dict) -> bool:
        cfg = ctx.test_config
        colors = rgbw_cfg.get('colors', DEFAULT_RGBW_COLORS)
        all_cfg = {**DEFAULT_RGBW_ALL, **rgbw_cfg.get('all', {})}
        driver_settings = {**DEFAULT_RGBW_SETTINGS, **rgbw_cfg.get('settings', {})}
        hold_seconds = rgbw_cfg.get('hold_load_time', cfg.get('hold_load_time', 4))
        passed = True

        print("\033[94mRunning RGBW Test\033[0m")

        # Station: PWM mode, so setPWMChannel() picks which output reaches the load
        controller.setContOutput(False)
        self.set_relays(None)                               # Same load relay as the load test (output2)
        load_mach.setResistance(rgbw_cfg.get('Load_CR', 22))

        # Node: RGBW mode with the test's cv/cc/cp, dim off until we're ready
        driver_settings['pwm_mode'] = rgbw_cfg.get('pwm_mode', 'RGBW_CV')
        driver_settings['pp'] = 0
        self.settings_on_all_drivers(ctx, 'actuator', driver_settings)
        self.set_dim(ctx, 100)

        try:
            # 1. One colour at a time, measured on that colour's PWM channel
            for color in colors:
                name = color['name']
                coap_client.secure_setting(ctx.ip, self.actuator(0), 'rgbw', color['rgbw'])
                time.sleep(1.0)
                print(f"RGBW {name}: {hex(color['rgbw'])} on PWM channel {color['pwm_channel']}")
                result = self.measure_pwm_channel(f"rgbw {name}", color['pwm_channel'], color['power'], hold_seconds)
                write.updateLog('rgbw_test', name, 'pass' if result.status else 'fail', result.average_power)
                if not result.status:          # Abort on the power prompt
                    return False

            # 2. All colours on: every PWM channel should carry about the same power
            coap_client.secure_setting(ctx.ip, self.actuator(0), 'rgbw', all_cfg['rgbw'])
            time.sleep(1.0)
            powers = []
            for color in colors:
                result = self.measure_pwm_channel(f"rgbw all ({color['name']})", color['pwm_channel'], all_cfg['power'], hold_seconds)
                if not result.status:
                    return False
                powers.append(result.average_power)

            spread = (max(powers) - min(powers)) / max(powers) * 100 if max(powers) else 100.0
            print(f"RGBW all: channel powers {[round(p, 2) for p in powers]} W, spread {spread:.1f}%")
            if spread > all_cfg['max_spread_percent']:
                print(f"\033[3;91mRGBW all: channels differ by {spread:.1f}%, more than {all_cfg['max_spread_percent']}%\033[3;0m")
                write.updateLog('rgbw_test', 'all', 'fail spread', round(spread, 1))
                passed = False
            else:
                write.updateLog('rgbw_test', 'all', 'pass spread', round(spread, 1))
        finally:
            load_mach.setOutputOn(False)
            self.set_dim(ctx, 0)

        controller.setContOutput(True)  # Restore the load test's continuous output for the rest of the tests
        write.updateLog('rgbw_test', 'pass' if passed else 'fail')
        return passed
