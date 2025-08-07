import select
import errno
import traceback
import inspect
from threading import Thread, Lock, Event

class Singleton(type):
    """
    Use this class by:

    class MyClass(metaclass=Singleton)

    and your class will have exactly one instance per set of constructor arguments, so calling the
    constructor again with the same arguments will get you the same instance. This is thread-safe

    Inheritance works also, with

    class MyClass(ParentClass, metaclass=Singleton)
    """
    _instance_dict = {}
    _init = {}
    _threadlock = Lock()

    def __init__(cls, name, bases, adict):
        cls._init[cls] = adict.get('__init__', None)

    def __call__(cls, *args, **kwargs):
        initialiser = cls._init[cls]
        if initialiser is not None:
            dkey = (cls, frozenset(inspect.getcallargs(initialiser, None, *args, **kwargs).items()))
        else:
            dkey = cls

        # Check, take lock, then check again. Avoids taking lock without need.
        if dkey not in cls._instance_dict:
            with cls._threadlock:
                if dkey not in cls._instance_dict:
                    cls._instance_dict[dkey] = super(Singleton, cls).__call__(*args, **kwargs)
        return cls._instance_dict[dkey]

class CPGErr(Exception):
    pass


class CPGThread(Thread, metaclass=Singleton):
    """
    Thread which handles CPG memberships. It keeps watch on all their filedescriptors
    using select() and calls appropriate callbacks when things happen.
    """

    def __init__(self, daemon=True):
        super().__init__(daemon=True)
        self._stop_flag = Event()
        self._members_lock = Lock()
        self._members = []

    def add(self, member):
        with self._members_lock:
            if member in self._members:
                raise CPGErr("Member already present")
            self._members.append(member)
            self.start()

    def remove(self, member):
        with self._members_lock:
            self._members.remove(member)

    def start(self):
        """
        Start handling events.
        """
        self._stop_flag.clear()
        if not self.is_alive():
            super().start()

    def wait(self):
        """
        Wait for the thread to end. May be used by those who just want to handle
        events.
        """
        self.join()

    def stop(self):
        """
        Orders the thread to stop. Used by those handling events who want to exit.

        Not strictly necessary now that this is a daemon thread; you do not have to
        do this if you don't want to as it will exit when all foreground threads exit.
        """
        self._stop_flag.set()

    def run(self):
        """
        Actual work method
        """
        try:
            select_timeout = 1.0
            while not self._stop_flag.is_set():
                members_by_fd = {}
                with self._members_lock:
                    mlist = [x for x in self._members]
                for mb in mlist:
                    # The "activate" method on a CorosyncCPG is idempotent
                    mb.activate()
                    if mb.is_active():
                        members_by_fd[mb.fd_get()] = mb
                if not members_by_fd:
                    # Nobody has an active FD, even after initialisation checked.
                    # Go to sleep for a little bit and wait for one. Mostly we won't
                    # encounter this as most users will add at least one member before
                    # calling start()
                    select.select([], [], [], 0.1)
                    continue

                try:
                    ret = select.select(list(members_by_fd.keys()), [], [], select_timeout)
                except OSError as e:
                    if e.errno == errno.EINTR:
                        continue  # interrupted by signal; does Python3 still do this?
                    else:
                        raise e  # not recoverable

                if not ret[0]:
                    # select_timeout happened
                    continue

                if not self._stop_flag.is_set():
                    for fd in ret[0]:
                        members_by_fd[fd].do_dispatch()

                # If we get here, the stop flag was set.
        except:
            traceback.print_exc()
