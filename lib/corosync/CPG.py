import os
from threading import Lock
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

    def cmap_get(self, key):
        """
        Utility method. Not actually related to Closed Process Groups; just gets
        corosync configuration keys.
        """
        return cpg.cmap_get(key)

    def activate(self):
        """
        Idempotent activate call. This initialises the connection to corosync and
        attempts to join the CPG identified by the group name supplied to the constructor.

        If will raise an exception if it fails.
        """
        # May be called from the background thread, by the send_message() method or when adding
        # the member to the CPGThread(), so needs to take the internal lock.
        with self._internal_lock:
            if self._handle:
                return
            self._handle = cpg.initialize(self)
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
            self._leaving = False
            self._addr = None
            self._fd = None
        # Finalize the (now cleared) _handle without holding the
        # lock.
        cpg.finalize(mh)
        # CPGThread is a singleton, so this is safe
        CPGThread().remove(self)

    def fd_get(self):
        """
        Returns the filedescriptor for the connection to Corosync. Used by the background
        CPGThread() to monitor for activity.
        """
        with self._internal_lock:
            if self._handle is None:
                return None
            if self._fd is None:
                self._fd = cpg.fd_get(self._handle)
            return self._fd

    def node_id(self):
        """
        Returns the local Corosync Node ID, or None if the object not active (no group membership)
        """
        with self._internal_lock:
            if self._handle is None:
                return None
            return cpg.local_get(self._handle)

    def address(self):
        """
        Returns a tuple of (node, pid, reason) which identifies the local group membership.
        In this instance "reason" is always 0, since this is not a join or leave message, but
        it is included for completeness as all addresses returned from corosync contain this field.
        """
        with self._internal_lock:
            ma = self._addr
        if ma is None:
            node = self.node_id()
            if node is not None:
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
        # We do not hold the internal lock when passing this call on
        self.config_change(members, left, joined)
        with self._internal_lock:
            leaving = self._leaving
        if leaving:
            # Look for our own node and pid in the list of nodes which
            # left. That indicates the leave is complete and we can
            # shut down.
            my_addr = self.address()
            for addr in left:
                if addr[0] == my_addr[0] and addr[1] == my_addr[1]:
                    self._shutdown()
                    break

    def config_change(self, members, left, joined):
        """
        Does nothing. Should be overriden by subclasses which want to act on a config change
        message.
        """
        pass

    def _deliver_fn(self, name, address, message):
        """
        Similar to the configuration change method, this passes the call on to
        a method which can be more safely overriden. Unlike configuration change,
        we don't really need any internal processing here.
        """
        self.message_received(address, message)

    def message_received(self, address, message):
        """
        Does nothing. Should be overriden by subclasses which want to act on a received message.
        """
        pass

    def send_message(self, message, guarantee=cpg.TYPE_AGREED):
        """
        Send a message. Practically speaking the guarantee is never going to change
        as according to the Corosync docs, only CPG_TYPE_AGREED and CPG_TYPE_FIFO are
        implemented, and they are the same thing anyway.

        You must make sure the CPG object has been added to the CPG Thread before calling
        this method. This is not done automatically here because adding the object to the
        thread is not idempotent.

        Returns True if the message was sent, False otherwise.

        The message will not be sent if the CPG is in the middle of shutting down.
        """
        # Make sure we've been activated. This might not have happened yet if we've
        # just been added to the background thread. It's idempotent so multiple calls
        # are fine.
        self.activate()
        cpg.mcast_joined(self._handle, guarantee, message)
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
            # dispatch_all. If that happens, we'll get an exception from cpg.dispatch_all()
            # and we can re-raise if it wasn't because we were shut down.
            #
            # We only get the exception because we raise one on any error from cpg_dispatch(),
            # and we can't reasonably check the error code from that because those errors are
            # (according to the manual) undocumented.
            with self._internal_lock:
                if self._handle is None:
                    return
            raise

