import os
from threading import Event, Lock
from corosync import corosync_cpg as cpg
from corosync.CPGThread import CPGThread, CPGErr

class CPG():
    """
    Class for covering membership of a named Corosync Closed Process Group.
    Provides blank callback methods which should be overriden by child classes.

    Needs to be added as a member of your CPGThread in order to do anything useful.
    """

    # Hide the C interface module but make some "constants" from it available
    # to users of this one.
    REASON_JOIN = cpg.REASON_JOIN
    REASON_LEAVE = cpg.REASON_LEAVE
    REASON_NODEUP = cpg.REASON_NODEUP
    REASON_NODEDOWN = cpg.REASON_NODEDOWN

    def __init__(self, group):
        self._internal_lock = Lock()
        self._group_name = group
        self._handle = None
        self._leaving = False
        self._ready = Event()
        self._fd = None
        self._addr = None
        self._debug_count = 0

    def groupname(self):
        return self._group_name

    def is_quorate(self):
        """
        Utility method. Not actually related to Closed Process Groups; just asks
        Corosync if it's quorate.
        """
        return cpg.get_quorate()

    def activate(self):
        """
        Idempotent activate call. This is only ever called from the backround
        handling thread.
        """
        with self._internal_lock:
            if self._handle:
                return
            self._handle = cpg.initialize(self)
            self._ready.clear()
            self._debug_count += 1
            cpg.join(self._handle, self._group_name)

    def deactivate(self):
        """
        Requests to leave the group. Does not actually shut down the object
        though; that is done by by the config change callback when it spots
        itself in the "members left" group.
        """
        with self._internal_lock:
            if self._handle and not self._leaving:
                cpg.leave(self._handle, self._group_name)
                self._leaving = True

    def _shutdown(self):
        with self._internal_lock:
            # Read and clear the _handle, and
            # forget other internal state
            mh = self._handle
            self._handle = None
            self._ready.clear()
            self._leaving = False
            self._addr = None
            self._fd = None
        # Finalize the (now cleared) _handle without holding the
        # lock.
        cpg.finalize(mh)
        # CPGThread is a singleton, so this is safe
        CPGThread().remove(self)

    def is_active(self):
        """
        Used by the CPGThread to determine whether it's worth adding this object
        to the check.
        """
        with self._internal_lock:
            return self._handle is not None

    def fd_get(self):
        with self._internal_lock:
            if self._handle is None:
                return None
            if self._fd is None:
                self._fd = cpg.fd_get(self._handle)
            return self._fd

    def node_id(self):
        """
        Returns the local Corosync Node ID, or None if not active yet
        """
        with self._internal_lock:
            if self._handle is None:
                return None
            return cpg.local_get(self._handle)

    def address(self):
        with self._internal_lock:
            ma = self._addr
        if ma is None:
            node = self.node_id()
            with self._internal_lock:
                self._addr = (node, os.getpid(), 0)
                ma = self._addr
        return ma

    def _confchg_fn(self, name, members, left, joined):
        """
        Called from C when a configuration change event occurs. We _handle certain
        object-internal housekeeping here and then pass the call on to a method
        which can be overridden by child classes.
        """
        self._debug_count += 1
        with self._internal_lock:
            ml = self._leaving
        if ml:
            my_addr = self.address()
            for _addr in left:
                # Address is a tuple of nodeid, pid, reason. We look for our own
                # nodeid and pid
                if _addr[0] == my_addr[0] and _addr[1] == my_addr[1]:
                    self._shutdown()
                    break
        else:
            # Raise the event indicating we are _ready. This clears send_message()
            # to operate safely.
            self._debug_count += 1
            self._ready.set()
        # We do not hold the internal lock when passing this call on
        self.config_change(members, left, joined)

    def config_change(self, members, left, joined):
        pass

    def _deliver_fn(self, name, address, message):
        """
        Similar to the configuration change method, this passes the call on to
        a method which can be more safely overriden. Unlike configuration change,
        we don't really need any internal processing here.
        """
        with self._internal_lock:
            pass
        # We do not hold the internal lock when passing this call on
        self.message_received(address, message)

    def message_received(self, address, message):
        pass

    def send_message(self, message, guarantee=cpg.TYPE_AGREED):
        """
        Send a message. Practically speaking the guarantee is never going to change
        as according to the Corosync docs, only CPG_TYPE_AGREED and CPG_TYPE_FIFO are
        implemented, and they are the same thing anyway.

        Returns True if the message was sent, False otherwise.

        The message will not be sent if the CPG is in the middle of shutting down.

        Will wait up to 5s for a join to complete and deliver the first config change
        message if necessary, but will throw an exception if that 5s is exceeded.
        """
        with self._internal_lock:
            if self._leaving:
                return False
        # Don't need or want the lock to check the _ready event status
        if not self._ready.is_set():
            if not self._ready.wait(5):
                with self._internal_lock:
                    if self._leaving:
                        return False
                    mc = self._debug_count
                raise CPGErr("CPG took too long to become _ready {mc}")
        with self._internal_lock:
            mh = self._handle
        if mh is None:
            raise CPGErr('CPG not active')
        cpg.mcast_joined(mh, guarantee, message)
        return True

    def do_dispatch(self):
        # Take the internal lock only just long enough to read the _handle's value
        # We don't want to perform the dispatch with the lock held because that
        # could deadlock
        with self._internal_lock:
            mh = self._handle
        try:
            cpg.dispatch_all(mh)
        except:
            # There is a (fairly high, on shutdown) chance that we finalize the CPG
            # and null our _handle between reading the _handle and completing the
            # dispatch_all. If that happens, we'll get and exception from cpg.dispatch_all()
            # and we can re-raise if it wasn't because we were shut down.
            with self._internal_lock:
                if self._handle is None:
                    return
            raise

