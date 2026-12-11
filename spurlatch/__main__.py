import argparse
import os
import signal
from threading import Thread

from spurlatch.disk.locking import VolumeBusy
from spurlatch.errors import DamagedVolume
from spurlatch.http.server import Server
from spurlatch.volume import Volume


def main():
    cli = argparse.ArgumentParser(description='启动岔栓写权服务')
    cli.add_argument('--host', default='127.0.0.1')
    cli.add_argument('--port', type=int, default=8946)
    cli.add_argument('--volume', default='.spur-volume')
    cli.add_argument('--instance-id', default=None,
                    help='对外响应头 X-Instance-Id 中的实例身份，缺省用进程号')
    args = cli.parse_args()
    try:
        volume = Volume(args.volume)
    except (OSError, DamagedVolume, VolumeBusy) as exc:
        cli.exit(2, f'无法打开卷：{exc}\n')
    try:
        with Server((args.host, args.port), volume) as server:
            server.instance_id = args.instance_id or f'pid-{os.getpid()}'

            def stop(signum, frame):
                Thread(target=server.shutdown, daemon=True).start()

            signal.signal(signal.SIGTERM, stop)
            signal.signal(signal.SIGINT, stop)
            print(f'岔栓监听 {server.server_address[0]}:{server.server_port}', flush=True)
            server.serve_forever(poll_interval=0.1)
    finally:
        volume.close()


if __name__ == '__main__':
    main()
