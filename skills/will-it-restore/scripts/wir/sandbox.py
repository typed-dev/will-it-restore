"""A throwaway container: no network, no ports, capped resources, backup mounted read-only."""
import json
import os
import secrets
import subprocess
import threading
import time

from .util import CannotTest

LABEL = "will-it-restore.run"
PID_LABEL = "will-it-restore.pid"
CAPS = ("CHOWN", "DAC_OVERRIDE", "FOWNER", "SETGID", "SETUID")


def docker(*args, stdin=None, timeout=120):
    try:
        return subprocess.run(["docker", *args], input=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, errors="replace", timeout=timeout)
    except FileNotFoundError:
        raise CannotTest("Docker is not installed or not on PATH")
    except subprocess.TimeoutExpired:
        raise CannotTest(f"docker {args[0]} did not finish in {timeout} s")


def require_local_docker():
    """A remote daemon could be a production server, and it cannot see local files anyway."""
    host = os.environ.get("DOCKER_HOST")
    if not host or os.environ.get("DOCKER_CONTEXT"):
        r = docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
        host = r.stdout.strip() if r.returncode == 0 else ""
    if not host.startswith(("unix://", "npipe://")):
        raise CannotTest("the active Docker context is not local; switch to a local one first")
    if docker("version", "--format", "{{.Server.Version}}").returncode != 0:
        raise CannotTest("Docker is not running")


def ensure_image(image):
    if docker("image", "inspect", image).returncode == 0:
        return
    if docker("pull", "-q", image, timeout=1800).returncode != 0:
        raise CannotTest(f"could not pull {image}; pass --image with one that exists for this platform")


class Sandbox:
    def __init__(self, image, backup, data_dir, env=(), command=(), volumes=(),
                 memory="2g", cpus="2", max_disk_gb=20, timeout=1800):
        self.image, self.backup, self.data_dir = image, backup, data_dir
        self.env, self.command, self.volumes = env, command, volumes
        self.memory, self.cpus = memory, cpus
        self.max_disk_mb, self.timeout = max_disk_gb * 1024, timeout
        self.run_id = secrets.token_hex(6)
        self.name = f"will-it-restore-{self.run_id}"
        self.cid = None
        self.stopped_because = None
        self._done = threading.Event()

    def __enter__(self):
        ensure_image(self.image)
        source = self.backup.replace('"', '""')
        args = [
            "create", "--pull", "never", "--name", self.name,
            "--label", f"{LABEL}={self.run_id}", "--label", f"{PID_LABEL}={os.getpid()}",
            "--network", "none", "--memory", self.memory, "--memory-swap", self.memory, "--cpus", self.cpus,
            "--pids-limit", "512", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            # Server logs quote failing rows, so they are never stored.
            "--log-driver", "none",
            "--mount", f'type=bind,"source={source}",target=/backup/in,readonly',
        ]
        for cap in CAPS:
            args += ["--cap-add", cap]
        for volume in self.volumes:
            args += ["-v", volume]
        for item in self.env:
            args += ["-e", item]
        try:
            r = docker(*args, self.image, *self.command)
            if r.returncode != 0:
                raise CannotTest(f"could not create the container: {r.stderr.strip()[-300:]}")
            self.cid = r.stdout.strip()
            r = docker("start", self.cid)
            if r.returncode != 0:
                raise CannotTest(f"could not start the container: {r.stderr.strip()[-300:]}")
        except BaseException:
            self.close()
            raise
        threading.Thread(target=self._watch, daemon=True).start()
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self._done.set()
        # The name is random and ours, so this cannot match a container we did not create.
        docker("rm", "-f", "-v", self.cid or self.name)

    def _watch(self):
        deadline = time.monotonic() + self.timeout
        while not self._done.wait(3):
            if time.monotonic() > deadline:
                self.stopped_because = f"the {self.timeout} s time limit was reached (raise --timeout)"
            else:
                try:
                    out = self.run("du", "-sm", self.data_dir).stdout.split()
                except CannotTest:
                    continue
                if out and out[0].isdigit() and int(out[0]) > self.max_disk_mb:
                    self.stopped_because = f"the restore grew past {self.max_disk_mb // 1024} GB (raise --max-disk-gb)"
            if self.stopped_because:
                docker("kill", self.cid)
                return

    def run(self, *args, stdin=None, timeout=None):
        return docker("exec", "-i", self.cid, *args, stdin=stdin, timeout=timeout or self.timeout)

    def check_alive(self):
        """Raise if the environment, not the backup, ended the restore."""
        if self.stopped_because:
            raise CannotTest(self.stopped_because)
        r = docker("inspect", "--format", "{{json .State}}", self.cid)
        state = json.loads(r.stdout) if r.returncode == 0 else {}
        if state.get("OOMKilled"):
            raise CannotTest(f"the restore ran out of memory at {self.memory} (raise --memory)")
        if not state.get("Running"):
            raise CannotTest("the container stopped unexpectedly")

    def wait_ready(self, *probe, seconds=180):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if self.run(*probe).returncode == 0:
                return
            self.check_alive()
            time.sleep(0.5)
        raise CannotTest("the database in the container did not start in time")

    def restore(self, script, errors, *args):
        """Run a bash pipeline and feed its stderr to the collector line by line."""
        started = time.monotonic()
        proc = subprocess.Popen(
            ["docker", "exec", self.cid, "bash", "-c", script, "restore", *args],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        try:
            for line in iter(lambda: proc.stderr.readline(65536), b""):
                errors.feed(line.decode("utf-8", "replace"))
            codes = proc.stdout.read().split()
            proc.wait()
        finally:
            if proc.poll() is None:
                proc.kill()
        seconds = time.monotonic() - started
        self.check_alive()
        return seconds, [int(c) for c in codes]


def leftovers():
    """Containers of earlier runs whose process is gone, e.g. after kill -9."""
    r = docker("ps", "-aq", "--no-trunc", "--filter", f"label={LABEL}")
    result = []
    for cid in r.stdout.split():
        pid = docker("inspect", "--format", f'{{{{index .Config.Labels "{PID_LABEL}"}}}}', cid).stdout.strip()
        try:
            os.kill(int(pid), 0)
        except (ProcessLookupError, ValueError):
            result.append(cid)
        except PermissionError:
            pass
    return result
