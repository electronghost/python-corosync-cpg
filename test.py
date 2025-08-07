#!/usr/bin/python3

from corosync.CPG import CPG
from corosync.CPGThread import CPGThread
from corosync import corosync_cpg as ocpg

class MyCPG(CPG):
    def config_change(self, members, left, joined):
        print("Got a config change!")

    def message_received(self, address, message):
        message = message.decode('utf-8')
        print(f"Received '{message}' from {address[0]}:{address[1]}")

if __name__ == "__main__":
    cpg = MyCPG("HATEXCHANGE")
    try:
        CPGThread().add(cpg)
        CPGThread().start()
        cpg.send_message("Tralfamadore")
        print(f"nodelist.node.0.ff={ocpg.cmap_get('nodelist.node.0.ff')}")
        CPGThread().stop()
    except:
        cpg.deactivate()
        CPGThread().stop()
        raise
