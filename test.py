#!/usr/bin/python3

from corosync.CPG import CPG
from corosync.CPGThread import CPGThread

class MyCPG(CPG):
    def config_change(self, members, left, joined):
        print("Got a config change!")

    def message_received(self, address, message):
        message = message.decode('utf-8')
        print(f"Received '{message}' from {address[0]}:{address[1]}")

if __name__ == "__main__":
    cpg = MyCPG("HATEXCHANGE", ev)
    try:
        CPGThread().add(cpg)
        CPGThread().start()
        cpg.send_message("Tralfamadore")
        CPGThread().stop()
    except:
        cpg.deactivate()
        CPGThread().stop()
