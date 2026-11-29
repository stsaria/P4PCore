from enum import IntEnum


class DHTPacketType(IntEnum):
    PING = 1
    PONG = 2
    FIND_NODE = 3
    FIND_NODE_RESPONSE = 4
    FIND_VALUE = 5
    FIND_VALUE_RESPONSE = 6
    STORE = 7
    STORE_RESPONSE = 8


class DHTConstants:
    NODE_ID_SIZE = 32
    RPC_ID_SIZE = 16
    BUCKET_SIZE = 20
    ALPHA = 3
