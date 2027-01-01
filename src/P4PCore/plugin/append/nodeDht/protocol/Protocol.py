from P4PCore.core.protocol.Protocol import SecurePacketElementSize


class NodeDHTPacketElementSize(SecurePacketElementSize):
    IP_ADDR_FAMILY = 1
    IPV4 = 4
    IPV6 = 16
    IP = max(IPV4, IPV6)
    PORT = 2
