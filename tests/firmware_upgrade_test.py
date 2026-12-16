import json
import time
import urllib.request

from context import TestContext

from services import coap_client

from frontend import prompt
from write import write

from procedures.test_procedure import OtaTarget


def fetch_version_json(version_url: str, timeout: float = 5.0) -> dict | None:
    """Download version.json from the station's http server. This is the same file the node reads,
    so it tells us which version the node SHOULD end up on. Returns None if the server can't be reached."""
    try:
        with urllib.request.urlopen(version_url, timeout=timeout) as response:
            return json.loads(response.read().decode())
    except Exception as e:
        print(f"\033[91mCould not read {version_url}: {e}\033[0m")
        return None


def push_ota(ctx: TestContext, target: OtaTarget, version_url: str, step_delay: float) -> None:
    """Same 3 steps the old functions_mini.firmware_upgrade_test used:
    tell the node where version.json is, have it read the file, then start the download."""
    print(f"Pushing OTA to {target.name} ({target.ota_resource})...")
    coap_client.putValue(ctx.ip, target.ota_resource, 'version_url', version_url)
    time.sleep(step_delay)
    coap_client.putValue(ctx.ip, target.ota_resource, 'fetch_version', 'true')
    time.sleep(step_delay)
    coap_client.putValue(ctx.ip, target.ota_resource, 'start', 'true')


def wait_for_version(ctx: TestContext, target: OtaTarget, expected: str, timeout_s: float,
                     poll_s: float = 5.0, must_go_quiet: bool = False) -> str:
    """Poll the version until it matches, or until timeout_s runs out. While the node is rebooting
    getValue returns '' (no answer), which just means keep waiting. Returns the last version seen.
    must_go_quiet=True: only accept the match after the chip has stopped answering at least once
    (used when re-flashing the SAME version, where the version alone can't tell 'done' from 'not started')."""
    start = time.time()
    last_seen = ''
    last_printed = None
    went_quiet = False
    while time.time() - start < timeout_s:
        found = str(coap_client.getValue(ctx.ip, target.version_resource, 'version', 3.0))
        if found: last_seen = found
        else: went_quiet = True
        if found != last_printed:  # Only print when something changes, to keep the console readable
            status = f"version {found}" if found else "no answer (rebooting?)"
            print(f"  {target.name}: {status} - {int(time.time() - start)}s")
            last_printed = found
        if found == expected and (went_quiet or not must_go_quiet):
            return found
        time.sleep(poll_s)
    return last_seen

def upgrade_target(ctx: TestContext, target: OtaTarget, version_url: str, expected: str) -> bool:
    cfg = ctx.test_config
    # Use this chip's own timeout if the yaml has one, otherwise the shared one
    timeout_s = cfg.get(target.timeout_key, cfg.get('seconds_to_wait_for_firmware_upgrade', 180))
    step_delay = cfg.get('firmware_upgrade_step_delay', 7.0)

    before = str(coap_client.getValue(ctx.ip, target.version_resource, 'version'))
    print(f"{target.name} is on {before or '(no answer)'}, upgrading to {expected}")
    same_version = (before == expected)
    if same_version:
        if not cfg.get('firmware_upgrade_force', False):
            # Pushing anyway makes the chip re-flash itself, and it would still be busy when the next test step starts
            print(f"\033[92m{target.name} is already on {expected}. Skipping its OTA.\033[0m")
            write.updateLog('firmware_upgrade', target.name, 'skip - already on', before)
            return True
        print(f"\033[93m{target.name} is already on {expected}, but firmware_upgrade_force is on: re-flashing. "
              f"Waiting for it to reboot before checking.\033[0m")

    push = True
    while True:
        if push:
            push_ota(ctx, target, version_url, step_delay)
        found = wait_for_version(ctx, target, expected, timeout_s, must_go_quiet=same_version)
        if found == expected:
            write.updateLog('firmware_upgrade', target.name, 'pass', found)
            return True

        print(f"\033[91m{target.name} OTA failed: version is {found or '(no answer)'}, expected {expected}\033[0m")
        choice = prompt.abort_retry_ignore_prompt(
            "Firmware Upgrade Failed",
            f"{target.name} is on {found or '(no answer)'} after {timeout_s}s. Expected {expected}."
        )
        print(f"Prompt answer: {choice}")
        if choice == "retry":
            # The chip may have finished while the prompt was open. Check before pushing the OTA again,
            # so a late finish is reported clearly instead of looking like Retry was skipped.
            now = str(coap_client.getValue(ctx.ip, target.version_resource, 'version'))
            if now == expected and not same_version:
                print(f"\033[92m{target.name} finished after the timeout: now on {now}. No need to push again.\033[0m")
                write.updateLog('firmware_upgrade', target.name, 'pass (late)', now)
                return True
            if now == '':
                # Not answering = still busy downloading/rebooting. Pushing again could interrupt it, so just keep waiting.
                print(f"{target.name} is still not answering (probably still updating). Waiting again without re-pushing...")
                push = False
            else:
                # Answering on the old version = this OTA attempt is over and didn't take. Push it again.
                print(f"Retrying OTA ({target.name} is on {now})...")
                push = True
            continue
        if choice == "ignore":
            print("Ignore was selected. Continuing test...")
            write.updateLog('firmware_upgrade', target.name, 'fail ignored', found)
            return True
        if choice is None:
            print("\nThe prompt closed without an answer. Treating it as Abort.")
        else:
            print("\nAbort was selected.")
        write.updateLog('firmware_upgrade', target.name, 'fail', found)
        return False

def run(ctx: TestContext) -> bool:
    print(f"\033[94mRunning Firmware Upgrade (OTA) Test\033[0m")
    cfg = ctx.test_config

    targets = ctx.Device.procedure().ota_targets(ctx)
    if not targets:
        print(f"{ctx.Device.name()} has no OTA firmware upgrade. Skipping.")
        return True

    http_server = str(cfg.get('http_server', '')).rstrip('/')
    if not http_server:
        print("http_server is not set in the test yaml. Cannot run firmware upgrade.")
        return False
    version_url = f"{http_server}/version.json"

    # Make sure the http server is up BEFORE telling the node to download from it
    while True:
        versions = fetch_version_json(version_url)
        if versions is not None:
            break
        choice = prompt.abort_retry_ignore_prompt(
            "Firmware Server Not Found",
            f"Could not read {version_url}. Start the http server, then press Retry."
        )
        if choice == "retry": continue
        if choice == "ignore":
            print("Ignore was selected. Skipping firmware upgrade.")
            return True
        return False

    for target in targets:
        expected = versions.get(target.version_json_key)
        if expected is None:
            print(f"\033[91m'{target.version_json_key}' is missing from version.json, cannot upgrade {target.name}\033[0m")
            return False
        if not upgrade_target(ctx, target, version_url, str(expected)):
            return False
    return True
