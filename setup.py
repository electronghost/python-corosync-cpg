#
# This file is part of python-corosync. Python-Corosync is free software
# that is made available under the MIT license. Consult the file "LICENSE"
# that is distributed together with this file for the exact licensing terms.
#
# Python-Corosync is copyright (c) 2008 by the python-corosync authors. See
# the file "AUTHORS" for a complete overview.

import os
import stat
from setuptools import setup, Extension


def find_corosync():
    """Find the corosync library path."""
    for path in ('/usr/lib64/corosync', '/usr/lib/corosync', '/usr/lib64', '/usr/lib'):
        try:
            lt = os.stat(os.path.join(path, "libcpg.so"))
            st = os.stat(path)
        except:
            lt = None
            st = None
        if lt and stat.S_ISDIR(st.st_mode):
            return path

library_dirs = [find_corosync()]

setup(
    name = 'python-corosync-cpg',
    version = '0.1',
    description = 'Corosync CPG bindings for Python',
    author = 'Tim Smith',
    author_email = 'Tim.Smith@cloud.com',
    license = 'MIT',
    classifiers = ['Development Status :: 4 - Beta',
        'Intended Audience :: Developers',
        'Programming Language :: Python'],
    package_dir = {'': 'lib'},
    packages = ['corosync'],
    ext_modules = [Extension('corosync.corosync_cpg', ['lib/corosync/corosync_cpg.c'],
                             libraries=['cpg', 'quorum', 'cmap'], library_dirs=library_dirs)],
)
