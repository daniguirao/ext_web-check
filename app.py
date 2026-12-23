"""One diagnostic at a time. Reading status never probes the network."""
from concurrent.futures import Future
from datetime import datetime, timezone
import hmac
import ipaddress
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

from flask import Flask, jsonify, request
import requests


app = Flask(__name__)
GUARD_URL = os.getenv('EXT_WEB_CHECK_GUARD_URL', 'http://servi2-media-streaming:8060/network/switch-guard')
MAX_SECONDS = 60
FIELDS = ('Public_IP', 'Location', 'Local_IP', 'Interface', 'Download-Speed', 'Upload-Speed')


def authorized_key():
    path = os.getenv('EXT_WEB_CHECK_API_KEY_FILE')
    if path:
        try:
            return Path(path).read_bytes().strip()
        except OSError:
            return b''
    return os.getenv('EXT_WEB_CHECK_API_KEY', '').strip().encode()


def get_network_info():
    """Only invoked in the bounded child process, never by GET or health checks."""
    import netifaces
    import speedtest

    response = requests.get('https://ipinfo.io/json', timeout=(2, 4), allow_redirects=False)
    response.raise_for_status()
    info = response.json()
    gateway = netifaces.gateways().get('default', {}).get(netifaces.AF_INET)
    interface = local_ip = 'Unavailable'
    if gateway:
        interface = gateway[1]
        local_ip = netifaces.ifaddresses(interface)[netifaces.AF_INET][0]['addr']
    probe = speedtest.Speedtest(timeout=5, secure=True)
    probe.get_best_server()
    return {
        'Public_IP': info['ip'],
        'Location': ', '.join((info.get('city', 'Unknown'), info.get('country', 'Unknown'))),
        'Local_IP': local_ip,
        'Interface': interface,
        'Download-Speed': round(probe.download() / 1_000_000, 2),
        'Upload-Speed': round(probe.upload() / 1_000_000, 2),
    }


class ProbeError(Exception):
    def __init__(self, code, status):
        super().__init__(code)
        self.code, self.status = code, status


def require_idle():
    try:
        response = requests.get(GUARD_URL, timeout=(1, 2), allow_redirects=False)
        state = response.json()
    except (requests.RequestException, ValueError):
        raise ProbeError('playback_unknown', 503) from None
    if (response.status_code != 200 or not isinstance(state, dict) or state.get('errors') != {}
            or type(state.get('active_sessions')) is not int or state['active_sessions'] < 0
            or type(state.get('safe_to_switch')) is not bool):
        raise ProbeError('playback_unknown', 503)
    if state['active_sessions'] or not state['safe_to_switch']:
        raise ProbeError('playback_active', 409)


def bounded_measurement():
    deadline = time.monotonic() + MAX_SECONDS
    require_idle()
    worker = subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), '--probe'],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        env={k: v for k, v in os.environ.items() if not k.startswith('EXT_WEB_CHECK_')})
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ProbeError('measurement_timeout', 504)
            try:
                output, _ = worker.communicate(timeout=min(1, remaining))
            except subprocess.TimeoutExpired:
                require_idle()
                continue
            if worker.returncode:
                raise ProbeError('measurement_failed', 502)
            require_idle()
            if time.monotonic() > deadline:
                raise ProbeError('measurement_timeout', 504)
            data = json.loads(output)
            if (not isinstance(data, dict) or not all(isinstance(data.get(k), str) and data[k] for k in FIELDS[:4])
                    or not all(type(data.get(k)) in (int,float) and math.isfinite(data[k]) and data[k] >= 0
                               for k in FIELDS[4:])):
                raise ProbeError('measurement_failed', 502)
            return {k: data[k] for k in FIELDS}
    finally:
        if worker.poll() is None:
            worker.kill()
            worker.communicate(timeout=2)


class Measurements:
    """The container serves one threaded process, with a shared in-flight result."""
    def __init__(self):
        self.lock = threading.Lock()
        self.pending = None
        self.latest = dict.fromkeys(FIELDS)
        self.measured_at = None
        self.last_error = None

    def _snapshot(self):
        age = None
        if self.measured_at:
            age = max(0, int((datetime.now(timezone.utc) - self.measured_at).total_seconds()))
        return {**self.latest, 'error': '0', 'running': self.pending is not None,
                'measured_at': self.measured_at.isoformat() if self.measured_at else None,
                'age_seconds': age, 'last_error': self.last_error}

    def snapshot(self):
        with self.lock:
            return self._snapshot()

    def measure(self):
        with self.lock:
            owner = self.pending is None
            if owner:
                self.pending = Future()
            job = self.pending
        if not owner:
            try:
                return job.result(timeout=MAX_SECONDS + 5)
            except TimeoutError:
                return {**self.snapshot(), 'error': 'measurement_timeout'}, 504

        data, error, status = None, None, 200
        try:
            data = bounded_measurement()
        except ProbeError as exc:
            error, status = exc.code, exc.status
        except Exception:
            error, status = 'measurement_failed', 502
        with self.lock:
            if data is not None:
                self.latest = data
                self.measured_at = datetime.now(timezone.utc)
            self.last_error = error
            self.pending = None
            response = {**self._snapshot(), 'error': error or '0'}, status
            job.set_result(response)
            return response


measurements = Measurements()


@app.get('/health')
def health():
    return jsonify(status='ok')


@app.get('/')
def index():
    return jsonify(measurements.snapshot())


@app.post('/measure')
def measure():
    try:
        internal = ipaddress.ip_address(request.remote_addr).is_private
    except ValueError:
        internal = False
    if not internal:
        return jsonify(error='internal_only'), 403
    key = authorized_key()
    if not key:
        return jsonify(error='measurement_disabled'), 503
    if not hmac.compare_digest(request.headers.get('X-API-Key', '').encode(), key):
        return jsonify(error='authentication_required'), 401
    result, status = measurements.measure()
    return jsonify(result), status


if __name__ == '__main__':
    if sys.argv[1:] == ['--probe']:
        print(json.dumps(get_network_info(), allow_nan=False))
    else:
        app.run(host='0.0.0.0', port=32111, threaded=True, use_reloader=False)
