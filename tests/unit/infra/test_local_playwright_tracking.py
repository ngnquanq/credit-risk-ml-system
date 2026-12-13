from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[3]
SUITE = "portals/e2e-local"


def test_local_playwright_sources_are_tracked_and_generated_files_are_ignored():
    tracked = subprocess.check_output(["git", "ls-files", "--", SUITE], cwd=ROOT, text=True).splitlines()
    sources = {
        f"{SUITE}/applicant.spec.ts",
        f"{SUITE}/global-setup.ts",
        f"{SUITE}/helpers.ts",
        f"{SUITE}/playwright.config.ts",
        f"{SUITE}/staff.spec.ts",
    }
    assert sources <= set(tracked), f"Missing tracked Playwright sources: {sorted(sources.difference(tracked))}"

    credentials = "scripts/local/.generated/credentials.txt"
    generated_dirs = (f"{SUITE}/test-results/", f"{SUITE}/playwright-report/")
    tracked_output = subprocess.check_output(
        ["git", "ls-files", "--", credentials, *generated_dirs], cwd=ROOT, text=True
    ).splitlines()
    assert not tracked_output, f"Tracked Playwright output: {tracked_output}"

    generated_files = {credentials, f"{generated_dirs[0]}.last-run.json", f"{generated_dirs[1]}index.html"}
    ignored = subprocess.run(
        ["git", "check-ignore", "--", *sorted(generated_files)], cwd=ROOT, capture_output=True, text=True
    )
    missing = generated_files.difference(ignored.stdout.splitlines())
    assert ignored.returncode == 0 and not missing, f"Paths Git did not ignore: {sorted(missing)} {ignored.stderr}"
