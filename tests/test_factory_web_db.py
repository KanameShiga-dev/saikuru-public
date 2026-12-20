"""Synthetic workload for WBS 1.3. Separate processes alone do not prove VM isolation."""
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from multiprocessing import get_context
from pathlib import Path
import sqlite3
import tempfile
import unittest


def database(path, channel):
    db = sqlite3.connect(path)
    try:
        db.execute('CREATE TABLE IF NOT EXISTS sample (id INTEGER PRIMARY KEY, value BLOB)')
        while True:
            command = channel.recv()
            if command is None:
                return
            if command:
                with db:
                    db.execute('INSERT OR REPLACE INTO sample VALUES (1, ?)', (command,))
            row = db.execute('SELECT value FROM sample WHERE id=1').fetchone()
            channel.send(row[0] if row else b'')
    finally:
        db.close()
        channel.close()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.respond(b'')

    def do_PUT(self):
        size = int(self.headers.get('Content-Length', '0'))
        if not 0 < size <= 64:
            self.send_error(400)
            return
        self.respond(self.rfile.read(size))

    def respond(self, value):
        self.server.channel.send(value)
        if not self.server.channel.poll(5):
            self.send_error(504)
            return
        result = self.server.channel.recv()
        self.send_response(200)
        self.send_header('Content-Length', str(len(result)))
        self.end_headers()
        self.wfile.write(result)


def serve(channel, control):
    with HTTPServer(('127.0.0.1', 0), Handler) as server:
        server.channel = channel
        server.timeout = 0.1
        control.send(server.server_port)
        while not control.poll():
            server.handle_request()


@contextmanager
def workload(path):
    ctx = get_context('spawn')
    db_end, web_end = ctx.Pipe()
    parent, child = ctx.Pipe()
    db = ctx.Process(target=database, args=(path, db_end))
    web = ctx.Process(target=serve, args=(web_end, child))
    db.start()
    web.start()
    try:
        if not parent.poll(10):
            raise TimeoutError('Web start')
        yield parent.recv()
    finally:
        parent.send('stop')
        web.join(6)
        web_end.send(None)
        db.join(6)
        for process in (web, db):
            if process.is_alive():
                process.terminate()
                process.join()
        for endpoint in (db_end, web_end, parent, child):
            endpoint.close()
        if web.exitcode or db.exitcode:
            raise RuntimeError('Test process failed to stop normally')


def exchange(port, data=None):
    client = HTTPConnection('127.0.0.1', port, timeout=6)
    try:
        client.request('GET' if data is None else 'PUT', '/', data)
        response = client.getresponse()
        if response.status != 200:
            raise RuntimeError(response.status)
        return response.read()
    finally:
        client.close()


class WorkloadTest(unittest.TestCase):
    def test_two_databases_and_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            first = Path(folder) / 'first.sqlite3'
            second = Path(folder) / 'second.sqlite3'
            with workload(second) as b:
                with workload(first) as a:
                    self.assertNotEqual(a, b)
                    self.assertEqual(exchange(a, b'alpha'), b'alpha')
                    self.assertEqual(exchange(b, b'beta'), b'beta')
                    self.assertEqual(exchange(a), b'alpha')
                self.assertEqual(exchange(b), b'beta')
                with workload(first) as restored:
                    self.assertEqual(exchange(restored), b'alpha')
                    self.assertEqual(exchange(b), b'beta')
        self.assertFalse(Path(folder).exists())
