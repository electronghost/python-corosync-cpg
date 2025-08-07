import os
from threading import Event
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
        self.group_name = group
        self.handle = None
        self.leaving = False
        self.ready = Event()
        self.fd = None
        self.addr = None
        self.members = []

    def groupname(self):
        return self.group_name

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
        if self.handle and not self.leaving:
            cpg.leave(self.handle, self.group_name)
            self.leaving = True

    def _shutdown(self):
        cpg.finalize(self.handle)
        # CPGThread is a singleton, so this is safe
        CPGThread().remove(self)
        self.ready.clear()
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
        if self.leaving:
            myaddr = self.address()
            for addr in left:
                # Address is a tuple of nodeid, pid, reason. We look for our own
                # nodeid and pid
                if addr[0] == myaddr[0] and addr[1] == myaddr[1]:
                    self._shutdown()
                    break
        else:
            # Raise the event indicating we are ready. This clears send_message()
            # to operate safely.
            if not self.ready.is_set():
                self.ready.set()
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
        if not self.ready.is_set():
            # Wait at most 5s to become ready
            if not self.ready.wait(5):
                raise CPGErr("CPG took too long to become ready")
        if self.handle is None:
            raise CPGErr('CPG not active')
        cpg.mcast_joined(self.handle, guarantee, message)

    def do_dispatch(self):
        if self.handle is None:
            # How did we even get here?
            return
        cpg.dispatch_all(self.handle)

