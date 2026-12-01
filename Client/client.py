# # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # #
#                                                                           #
#   OpenBench is a chess engine testing framework by Andrew Grant.          #
#   <https://github.com/AndyGrant/OpenBench>  <andrew@grantnet.us>          #
#                                                                           #
#   OpenBench is free software: you can redistribute it and/or modify       #
#   it under the terms of the GNU General Public License as published by    #
#   the Free Software Foundation, either version 3 of the License, or       #
#   (at your option) any later version.                                     #
#                                                                           #
#   OpenBench is distributed in the hope that it will be useful,            #
#   but WITHOUT ANY WARRANTY; without even the implied warranty of          #
#   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the           #
#   GNU General Public License for more details.                            #
#                                                                           #
#   You should have received a copy of the GNU General Public License       #
#   along with this program.  If not, see <http://www.gnu.org/licenses/>.   #
#                                                                           #
# # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # #

import argparse
import importlib
import json
import os
import requests
import shutil
import tempfile
import time
import traceback
import zipfile
from contextlib import contextmanager


@contextmanager
def client_update_lock(directory):
    with open(os.path.join(directory, '.client-update.lock'), 'a+b') as handle:
        if os.name == 'nt':
            import msvcrt
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b'0')
                handle.flush()
            while True:
                try:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == 'nt':
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

class BadVersionException(Exception):
    def __init__(self, message='Wrong Client Version'):
        self.message = message
        super().__init__(self.message)

def url_join(*args):

    # Join a set of URL paths while maintaining the correct format
    return '/'.join([f.lstrip('/').rstrip('/') for f in args]) + '/'

def try_forever(func, args, message, timeout=15):

    # Execute func(arg1, arg2, ...) until success

    while True:

        try:
            return func(*args)

        except BadVersionException:
            raise

        except Exception as exception:
            print ('\n\n' + message)
            print ('[Note] Sleeping for %d seconds' % (timeout))
            print ('[Note] Traceback:')
            traceback.print_exc()
            print ()

        time.sleep(timeout)


def has_worker():
    try:
        import worker
        return True
    except ImportError:
        return False

def custom_help(default_help):

    print (default_help)

    if has_worker():
        import worker
        importlib.reload(worker)
        worker.run_openbench_worker(None)

    exit()

def parse_arguments():

    # We can use ENV variables for the Username, Passwords, and Servers
    req_user   = 'OPENBENCH_USERNAME' not in os.environ
    req_pass   = 'OPENBENCH_PASSWORD' not in os.environ
    req_server = 'OPENBENCH_SERVER'   not in os.environ

    help_user   = 'Username. May also be provided via OPENBENCH_USERNAME environment variable'
    help_pass   = 'Password. May also be provided via OPENBENCH_PASSWORD environment variable'
    help_server = 'Server URL. May also be provided via OPENBENCH_SERVER environment variable'

    # Pretty formatting
    p = argparse.ArgumentParser(
        formatter_class=lambda prog:
            argparse.ArgumentDefaultsHelpFormatter(prog, max_help_position=10)
    )

    # Create and parse all arguments into a raw format
    p.add_argument('-U', '--username'           , help=help_user                , required=req_user  )
    p.add_argument('-P', '--password'           , help=help_pass                , required=False     )
    p.add_argument('-S', '--server'             , help=help_server              , required=req_server)
    p.add_argument(      '--clean'              , help='Force New Client'       , action='store_true')
    p.add_argument(      '--no-client-downloads', help='NEVER download a client', action='store_true')
    p.add_argument('--training-directory', default=os.environ.get('MATTBENCH_WORKER_DIRECTORY', os.path.abspath('training-work')))

    # Override, to possibly print worker.py's help as well as client.py's
    p.print_help = lambda: custom_help(p.format_help())

    # Replace with ENV variables if needed
    args, unknown = p.parse_known_args()
    args.username = args.username if args.username else os.environ['OPENBENCH_USERNAME']
    args.password = args.password or os.environ.get('OPENBENCH_PASSWORD')
    args.server   = args.server   if args.server   else os.environ['OPENBENCH_SERVER'  ]
    args.worker_identity = None
    identity_path = os.path.join(args.training_directory, 'identity.json')
    if not args.password and os.path.isfile(identity_path):
        with open(identity_path, encoding='utf-8') as source:
            identity = json.load(source)
        if identity.get('registered') and identity.get('server') == args.server.rstrip('/') and identity.get('username') == args.username:
            args.worker_identity = {'worker_id': identity['worker'], 'worker_token': identity['token']}
    if not args.password and not args.worker_identity:
        import getpass
        args.password = getpass.getpass('MattBench password: ')

    return args

def download_client_files(args):

    try: # Reponse may contain an error header for invalid credentials
        payload     = { 'username' : args.username, 'password' : args.password }
        target      = url_join(args.server, 'clientVersionRef')
        version_ref = requests.post(target, data=payload).json()

    except:
        raise Exception('Unable to retrieve Client Version from OpenBench server')

    try: # Download the entire .zip for the branch / tag / commit ref
        repo_url = version_ref['client_repo_url']
        repo_ref = version_ref['client_repo_ref']
        response = requests.get(url_join(repo_url, 'archive', '%s.zip' % (repo_ref)))
        assert response.status_code == 200

    except:
        raise Exception('Unable to retrieve .zip archive from Github')

    try: # Save to .zip, extract, and copy contents

        # Save response content to a temp file
        with tempfile.TemporaryFile() as temp_zip_file:
            temp_zip_file.write(response.content)

            # Extract the zip with a temp file
            with tempfile.TemporaryDirectory() as temp_dir:
                with zipfile.ZipFile(temp_zip_file) as zip_file:
                    zip_file.extractall(temp_dir)

                # Copy all files except client.py
                client_dirs = [os.path.join(temp_dir, name, 'Client') for name in os.listdir(temp_dir)]
                client_dirs = [path for path in client_dirs if os.path.isfile(os.path.join(path, 'worker.py'))]
                if len(client_dirs) != 1:
                    raise ValueError('Client archive must contain one Client/worker.py')
                client_dir = client_dirs[0]
                destination = os.path.dirname(os.path.abspath(__file__))
                with client_update_lock(destination):
                    for root, dirs, files in os.walk(client_dir):
                        for file in files:
                            if file == 'client.py':
                                continue
                            relative = os.path.relpath(os.path.join(root, file), client_dir)
                            target = os.path.join(destination, relative)
                            os.makedirs(os.path.dirname(target), exist_ok=True)
                            descriptor, temporary = tempfile.mkstemp(dir=os.path.dirname(target), prefix='.client-update-')
                            os.close(descriptor)
                            try:
                                shutil.copy2(os.path.join(root, file), temporary)
                                os.replace(temporary, target)
                            finally:
                                if os.path.exists(temporary):
                                    os.unlink(temporary)

    except:
        raise Exception('Unable to extract .zip archive contents')


if __name__ == '__main__':

    # Use client.py's path as the base pathway
    worker_root = os.environ.get('OPENBENCH_WORKER_ROOT', os.path.dirname(os.path.abspath(__file__)))
    os.makedirs(worker_root, exist_ok=True)
    os.chdir(worker_root)

    args = parse_arguments()

    if args.no_client_downloads and not has_worker():
        raise Exception('Client missing, and --no-client-downloads provided')

    if args.clean or not has_worker():
        print ('[NOTE] Downloading Client...')
        try_forever(download_client_files, [args], 'Failed to download Client files')

    from client import BadVersionException

    last_update = None
    while True:

        try:
            import worker
            importlib.reload(worker)
            worker.run_openbench_worker(args)

        except BadVersionException as error:

            if args.no_client_downloads:
                raise Exception('Client update requested, but --no-client-downloads provided')

            update = (worker.CLIENT_VERSION, str(error))
            if update == last_update:
                raise RuntimeError('Downloaded client is still rejected by the server: %s. Check the server client version and repository reference.' % error) from None
            last_update = update
            print ('[NOTE] Downloading newer version of Client...')
            try_forever(download_client_files, [args], 'Failed to download Client files')

        except KeyboardInterrupt:
            print('\nWorker interrupted; exiting.', flush=True)
            break
