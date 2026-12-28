/**
 * Import this FIRST in a test that builds the host's native control or starts the host: it points the per-user places the host writes to
 * (the settings file Control reads, the components folder, the app's local data) at a scratch folder.
 * On 2026-10-24 a host test run rewrote the owner's real %LOCALAPPDATA%\Strata\app-settings.json (its data_dir became a deleted test folder).
 */
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

if (!process.env.STRATA_TEST_KEEP_PROFILE) {
  const scratch = mkdtempSync(join(tmpdir(), 'strata-host-test-profile-'));
  process.env.STRATA_SETTINGS_FILE = join(scratch, 'app-settings.json');
  process.env.STRATA_COMPONENTS_DIR = join(scratch, 'components');
  process.env.LOCALAPPDATA = join(scratch, 'Local');
  process.env.APPDATA = join(scratch, 'Roaming');
  process.env.XDG_DATA_HOME = join(scratch, 'xdg-data');
  process.env.XDG_STATE_HOME = join(scratch, 'xdg-state');
  process.env.XDG_CONFIG_HOME = join(scratch, 'xdg-config');
}

/** Wait for the endpoint under test, not an assumed sub-8s cold start.
 * Owner-only ACLs and first-run component detection can be slow on Windows. */
export async function waitForTestHost(child, url, timeout = 35000) {
  const end = Date.now() + timeout;
  let why = 'no response';
  do {
    if (child.exitCode !== null || child.signalCode != null) {
      throw new Error(`the host exited: ${child.signalCode || child.exitCode}`);
    }
    try {
      const response = await fetch(url, { signal: AbortSignal.timeout(1500) });
      await response.arrayBuffer();
      if (response.status === 200) return;
      why = 'HTTP ' + response.status;
    } catch (e) { why = e.cause?.code || e.message; }
    await new Promise(r => setTimeout(r, 100));
  } while (Date.now() < end);
  throw new Error(`No test host at ${url} after ${timeout} ms: ${why}`);
}

/** A failed or already-closed process must never leave us waiting for a past exit event. */
export async function stopTestHost(child) {
  if (child.exitCode !== null || child.signalCode != null) return;
  const done = new Promise(resolve => child.once('exit', resolve));
  if (child.kill('SIGKILL')) await done;
}
