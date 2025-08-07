import select
import errno
import traceback
import os
import inspect
from threading import Thread
from corosync_cpg import corosync_cpg as cpg

class SingletonWithArgs(type):
    _instances = {}
    _init = {}

    def __init__(cls, name, bases, dct):
        cls._init[cls] = dct.get('__init__', None)

    def __call__(cls, *args, **kwargs):
        init = cls._init[cls]
        if init is not None:
            key = (cls, frozenset(
                    inspect.getcallargs(init, None, *args, **kwargs).items()))
        else:
            key = cls

        if key not in cls._instances:
            cls._instances[key] = super(SingletonWithArgs, cls).__call__(*args, **kwargs)
        return cls._instances[key]

class CPGErr(Exception):
    pass


class CPGThread(Thread, metaclass=SingletonWithArgs):
    """
    Thread which handles CPG memberships. It keeps watch on all their filedescriptors
    using select() and calls appropriate callbacks when things happen.
    """

    def __init__(self):
        super().__init__()
        self.members = []

    def add(self, member):
        if member in self.members:
            raise CPGErr("Member already present")
        self.members.append(member)

    def remove(self, member):
        self.members.remove(member)

    def start(self):
        """
        Start handling events.
        """
        super().start()

    def stop(self):
        """
        Stops handling events and exits
        """
        self.stop_flag = True
        self.join()

    def wait(self):
        """
        This is for things which just want to run and run, handling events.
        """
        self.join()

    def run(self):
        """
        Actual work method
        """
        try:
                select_timeout = 1.0
                self.stop_flag = False
                for m in self.members:
                    # The "activate" method on a CorosyncCPG is idempotent
                    m.activate()
                while not self.stop_flag:
                    members_by_fd = {}
                    for m in self.members:
                        if m.is_active():
                            members_by_fd[m.fd_get()] = m
                    if not members_by_fd:
                        # Nobody has an active FD, even after initialisation checked.
                        # Go to sleep for a little bit and wait for one. Mostly we won't
                        # encounter this as most users will add at least one member before
                        # calling start()
                        select.select([], [], [], select_timeout)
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

                    if not self.stop_flag:
                        for fd in ret[0]:
                            members_by_fd[fd].do_dispatch()

                # If we get here, the stop flag was set.
        except:
                traceback.print_exc()


class CorosyncCPG():
    """
    Class for covering membership of a named Corosync Closed Process Group.
    Provides blank callback methods which should be overriden by child classes.

    Needs to be added as a member of your CPGThread in order to do anything useful.
    """
    def __init__(self, group):
        self.group_name = group
        self.handle = None
        self.leaving = False
        self.fd = None
        self.addr = None
        self.members = []

    def is_quorate(self):
        """
        Utility method. Not actually related to Closed Process Groups; just asks
        Corosync if it's quorate.
        """
        return cpg.get_quorate()

    def activate(self):
        if self.handle:
            return
        self.handle = cpg.initialize(self)
        cpg.join(self.handle, self.group_name)

    def deactivate(self):
        """
        Requests to leave the group. Does not actually shut down the object
        though; that is done by by the config change callback when it spots
        itself in the "members left" group.
        """
        if not self.leaving:
            cpg.leave(self.handle, self.group_name)
            self.leaving = True

    def _shutdown(self):
        cpg.finalize(self.handle)
        self.handle = None
        self.leaving = False
        self.addr = None
        self.fd = None
        self.members = []

    def is_active(self):
        """
        Used by the CPGThread to determine whether it's worth adding this object
        to the check.
        """
        return self.handle is not None

    def fd_get(self):
        if self.handle is None:
            return None
        if self.fd is None:
            self.fd = cpg.fd_get(self.handle)
        return self.fd

    def node_id(self):
        """
        Returns the local Corosync Node ID, or None if not active yet
        """
        if self.handle is None:
            return None
        return cpg.local_get(self.handle)

    def address(self):
        if self.addr is None:
            self.addr = (self.node_id(), os.getpid(), 0)
        return self.addr

    def _confchg_fn(self, name, members, left, joined):
        """
        Called from C when a configuration change event occurs. We handle certain
        object-internal housekeeping here and then pass the call on to a method
        which can be overridden by child classes.
        """
        myaddr = self.address()
        for addr in left:
            # Address is a tuple of nodeid, pid, reason. We look for our own
            # nodeid and pid
            if addr[0] == myaddr[0] and addr[1] == myaddr[1]:
                self._shutdown()
        self.config_change(members, left, joined)

    def config_change(self, members, left, joined):
        pass

    def _deliver_fn(self, name, address, message):
        """
        Similar to the configuration change method, this passes the call on to
        a method which can be more safely overriden. Unlink configuration change,
        we don't really need any internal processing here.
        """
        self.message_received(address, message)

    def message_received(self, address, message):
        pass

    def send_message(self, message, guarantee=cpg.TYPE_AGREED):
        """
        Send a message. Practically speaking the guarantee is never going to change
        as according to the Corosync docs, only CPG_TYPE_AGREED and CPG_TYPE_FIFO are
        implemented, and they are the same thing anyway.
        """
        if self.handle is None:
            raise CPGErr('Service not active')
        cpg.mcast_joined(self.handle, guarantee, message)

    def do_dispatch(self):
        if self.handle is None:
            # How did we even get here?
            return
        cpg.dispatch_all(self.handle)

