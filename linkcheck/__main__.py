import argparse
import logging
import os
from dataclasses import replace
from pathlib import Path

from waitress import serve

from .app import create_app
from .config import Config
from . import __version__


def _port(value):
    try:
        port = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError('Port muss eine Zahl sein.') from None
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError('Port muss zwischen 1 und 65535 liegen.')
    return port


def main(argv=None):
    parser = argparse.ArgumentParser(description='SeedPatrol – Radarr und Sonarr mit qBittorrent oder Qui abgleichen.')
    parser.add_argument('--version', action='version', version=f'%(prog)s {__version__}')
    parser.add_argument('--host', default=os.getenv('HOST', '0.0.0.0'), help='HTTP-Bind-Adresse (Standard: alle Interfaces)')
    parser.add_argument('--port', type=_port, help='HTTP-Port; überschreibt PORT (Standard: 8090)')
    parser.add_argument('--config-dir', type=Path, help='Beschreibbarer Ordner für Einstellungen, SQLite und Journale')
    args = parser.parse_args(argv)
    logging.basicConfig(level=os.getenv('LOG_LEVEL', 'INFO').upper(),
                        format='%(asctime)s %(levelname)s %(message)s')
    config = Config.from_env()
    if args.port is not None:
        config = replace(config, port=args.port)
    if args.config_dir is not None:
        config = replace(config, config_dir=args.config_dir.expanduser().resolve())
    app = create_app(config)
    automation = app.extensions['linkcheck_automation']
    automation.start()
    try:
        serve(app, host=args.host, port=config.port, threads=6,
              max_request_body_size=16 * 1024 * 1024 + 64 * 1024, clear_untrusted_proxy_headers=True)
    finally:
        automation.stop()


if __name__ == '__main__':
    main()
