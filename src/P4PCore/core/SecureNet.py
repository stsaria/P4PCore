from dataclasses import dataclass
from logging import Logger
import os
from enum import auto as a
from collections.abc import Callable
from cachetools import TTLCache

from P4PCore.core.UserNet import UserNet
from P4PCore.core.event.SecureNetFinishedToHelloOnRecverEvent import SecureNetFinishedToHelloOnRecverEvent, SecureNetFinishedToHelloOnRecverEventResult
from P4PCore.core.event.SecureNetStartedToHelloOnRecver import SecureNetStartedToHelloOnRecver
from P4PCore.common.manager.Events import Events
from P4PCore.common.model.Signer import Signer
from P4PCore.common.model.HashableMLDSA65PublicKey import HashableMLDSA65PublicKey
from P4PCore.core.abstract.NetHandler import NetHandler
from P4PCore.common.model.Response import Response
from P4PCore.common.model.NodeIdentify import NodeIdentify
from P4PCore.common.manager.WaitingResponses import WaitingResponses
from P4PCore.common.model.WaitingResponse import WaitingResponse
from P4PCore.common.model.WaitingResponseInfo import WaitingResponseInfo
from P4PCore.core.Net import Net
from P4PCore.core.FragmentNet import FragmentNet
from P4PCore.common.util.BytesCoverter import *
from P4PCore.core.protocol.Protocol import *
from P4PCore.core.model.Encrypter import Encrypter, EncrypterOnFirstNode, EncrypterOnSecondNode
from P4PCore.common.util import BytesSplitter

@dataclass
class _HelloStorage:
    otherPartyPublicKey:HashableMLDSA65PublicKey | None = None
    otherPartyHybridKEMPublicKeyBytes:bytes | None = None
    myChallengeToken:bytes | None = None
    encrypter:EncrypterOnFirstNode | EncrypterOnSecondNode | None = None

class SecureNet(NetHandler):
    """
    Provide secure peer-to-peer communication with Ed25519/X25519-based and AES handshakes and encryption.
    """
    def __init__(
        self,
        net:Net,
        fragmentNet:FragmentNet,
        userNet:UserNet,
        signer:Signer,
        getLoggerFunc:Callable[[str], Logger],
        events:Events,
        magic:bytes,
        helloingsMaxSize:int = 100,
        helloingsTimeoutSeconds:float = 4
    ):
        """
        Create a new secure network handler and register it with the user network.
        :param net: The underlying network instance to use for secure communication.
        :param fragmentNet: The fragmented datagram network used to send packets.
        :param userNet: The user network registry used to register this secure handler.
        :param signer: The signer used to authenticate secure connections.
        :param getLoggerFunc: The function used to create the secure network logger.
        :param events: The event manager used for secure network event notifications.
        :param magic: A byte string representing the packet flag.
        :param helloingsMaxSize: Maximum size of the ongoing hello handshake cache (> 0).
        :param helloingsTimeoutSeconds: Timeout in seconds for the hello handshake cache TTL (> 0).
        """

        self._net:Net = net
        self._fragmentNet:FragmentNet = fragmentNet
        self._signer:Signer = signer
        self._logger:Logger = getLoggerFunc(__name__)
        self._waitingResponses:WaitingResponses = WaitingResponses()
        self._encrypters:dict[tuple[str, int], Encrypter] = {}
        self._handlers:set[NetHandler] = set()

        self._events:Events = events
        self._magic:bytes = magic
        self._mainDataPacketHeader:bytes = (
            itob(PacketFlag.SECURE, SecurePacketElementSize.PACKET_FLAG)
            +itob(ModeFlag.MAIN_DATA, SecurePacketElementSize.MODE_FLAG)
        )

        if helloingsMaxSize <= 0:
            raise ValueError("helloingsMaxSize > 0")
        elif helloingsTimeoutSeconds <= 0:
            raise ValueError("helloingsTimeoutSeconds > 0")
        self._helloings:TTLCache[tuple[str, int], _HelloStorage | None] = TTLCache(maxsize=helloingsMaxSize, ttl=helloingsTimeoutSeconds)

        self._confirmedAddrsToMLDSA65PublicKeys:dict[tuple[str, int], HashableMLDSA65PublicKey] = {}

        if not userNet.registerHandler(itob(PacketFlag.SECURE, PacketElementSize.PACKET_FLAG), self):
            raise Exception("Cannot register for NetHandler. May be another handler registered for the same flag.")

    def registerHandler(self, handler:NetHandler) -> bool:
        """
        Register a handler that will receive decrypted secure packets.
        :param handler: The handler to register for secure packet dispatch.
        :return: True if the handler was successfully registered; otherwise False.
        """
        if handler in self._handlers:
            return False
        self._handlers.add(handler)
        return True

    @property
    def confirmedAddrsToPublicKeys(self) -> dict[tuple[str, int], HashableMLDSA65PublicKey]:
        return self._confirmedAddrsToMLDSA65PublicKeys.copy()

    class HelloResult(IntEnum):
        SUCCESS = a()
        NET_HAS_STAERED_YET = a()
        OTHER_FUNC_IS_ALREADY_TRYING_TO_CONNECT = a()
        ALREADY_CONNECTED = a()
        ALREADY_CONNECTED_BUT_DIFFERENT_PUBLIC_KEY = a()
        FAILED_FIRST_HELLO = a()
    async def hello(self, nodeIdentify:NodeIdentify, timeoutSeconds:float | None = 2, firstHelloAttempts:int | None=3, secondHelloVolume:int=1, encryptionSeqWindowSize:int=2048) -> HelloResult:
        """
        Establish a secure connection with the given node.
        :param nodeIdentify: The remote node identity to connect to.
        :param timeoutSeconds: The timeout used while waiting for challenge responses.
        :param firstHelloAttempts: The number of first-hello attempts to make before failing (> 0 || == None).
        :param secondHelloVolume: The number of second-hello attempts to send once the first stage succeeds (> 0).
        :param encryptionSeqWindowSize: The sequence window size used by the X25519/AES encrypter (> 0).
        :return: The result of the connection attempt.
        """

        if firstHelloAttempts is not None and firstHelloAttempts <= 0:
            raise ValueError("firstHelloAttempts > 0 || firstHelloAttempts == None")
        elif secondHelloVolume <= 0:
            raise ValueError("secondHelloVolume > 0")
        elif encryptionSeqWindowSize <= 0:
            raise ValueError("encryptionSeqWindowSize > 0")

        if nodeIdentify.addr in self._encrypters:
            if self._confirmedAddrsToMLDSA65PublicKeys.get(nodeIdentify.addr) == nodeIdentify.publicKey:
                return self.HelloResult.ALREADY_CONNECTED
            else:
                return self.HelloResult.ALREADY_CONNECTED_BUT_DIFFERENT_PUBLIC_KEY
        if nodeIdentify.addr in self._helloings:
            return self.HelloResult.OTHER_FUNC_IS_ALREADY_TRYING_TO_CONNECT
        self._helloings[nodeIdentify.addr] = _HelloStorage()
        
        encrypter = EncrypterOnFirstNode(encryptionSeqWindowSize)
        with self._waitingResponses.open(
            WaitingResponse[tuple[HashableMLDSA65PublicKey, bytes], tuple[bytes, bytes, bytes]](
                WaitingResponseInfo(nodeIdentify.addr),
                otherInfo=(nodeIdentify.publicKey, (nextChallengeToken := os.urandom(ANY_UNIQUE_RANDOM_BYTES_SIZE)))
            )
        ) as c:
            success = False
            i = 0
            while firstHelloAttempts is None or i < firstHelloAttempts:
                if not self._fragmentNet.sendTo(
                    (
                        itob(PacketFlag.SECURE, SecurePacketElementSize.PACKET_FLAG)
                        +itob(ModeFlag.HELLO, SecurePacketElementSize.MODE_FLAG)
                        +c.waitingResponse.waitingResponseInfo.identify
                        +nextChallengeToken
                        +self._signer.publicKey.publicKeyBytes
                        +encrypter.myHybridKEMPublicKeyBytes
                    ),
                    nodeIdentify.addr
                ):
                    self._helloings.pop(nodeIdentify.addr, None)
                    return self.HelloResult.NET_HAS_STAERED_YET
                r = await c.waitingResponse.waitAndGet(timeoutSeconds)
                if r is not None:
                    success = True
                    break
                c.waitingResponse.newFuture()
                i += 1
        if not success:
            self._helloings.pop(nodeIdentify.addr, None)
            return self.HelloResult.FAILED_FIRST_HELLO
        
        nextChallengeToken, recversHybridKEMCipherText, aesSalt = r.value
        encrypter.salt = aesSalt
        encrypter.derive(recversHybridKEMCipherText)

        for _ in range(secondHelloVolume):
            self._fragmentNet.sendTo(
                (
                    itob(PacketFlag.SECURE, SecurePacketElementSize.PACKET_FLAG)
                    +itob(ModeFlag.SECOND_HELLO, SecurePacketElementSize.MODE_FLAG)
                    +await self._signer.sign(nextChallengeToken+encrypter.myHybridKEMPublicKeyBytes)
                ),
                nodeIdentify.addr
            )

        self._confirmedAddrsToMLDSA65PublicKeys[nodeIdentify.addr] = nodeIdentify.publicKey
        self._encrypters[nodeIdentify.addr] = encrypter
        self._helloings.pop(nodeIdentify.addr)

        return self.HelloResult.SUCCESS

    class SendToSecureResult(IntEnum):
        SUCCESS = a()
        DATA_IS_TOO_LARGE = a()
        NODE_HASNT_BEEN_CONNECTED = a()
        LOW_LEVEL_ERROR = a()
    def sendToSecure(
        self,
        data:bytes,
        node:tuple[str, int] | NodeIdentify,
        allowFragmentation:bool = True
    ) -> SendToSecureResult:
        """
        Send encrypted data to the target node.
        :param data: The plaintext payload to encrypt and send.
        :param node: The destination addr or node identity.
        :param allowFragmentation: Whether oversized packets may be sent via FragmentNet.
        :return: The status of the send operation.
        """
        addr = node.addr if isinstance(node, NodeIdentify) else node
        
        if not (encrypter := self._encrypters.get(addr)):
            return self.SendToSecureResult.NODE_HASNT_BEEN_CONNECTED
        
        seq, encryptedData = encrypter.encrypt(data)

        packet = (
            self._mainDataPacketHeader
            +itob(seq, SecurePacketElementSize.SEQ)
            +encryptedData
        )
        sender = (
            self._fragmentNet.sendTo
            if allowFragmentation and len(self._magic) + len(packet) > SOCKET_BUFFER
            else self._net.sendTo
        )
        return self.SendToSecureResult.SUCCESS if sender(packet, addr) else self.SendToSecureResult.LOW_LEVEL_ERROR

    def bye(self, node:NodeIdentify | tuple[str, int]) -> bool:
        """
        Disconnect from the specified node.
        :param node: The remote node identity or network address to disconnect.
        :return: True if a connection was removed; otherwise False.
        """
        addr = node.addr if isinstance(node, NodeIdentify) else node
        removed = self._encrypters.pop(addr, None)
        self._confirmedAddrsToMLDSA65PublicKeys.pop(addr, None)
        return removed is not None

    async def _recvHello(self, data:bytes, addr:tuple[str, int]) -> None:
        # for recvers
        if addr in self._helloings:
            return
        helloStorage = self._helloings[addr] = _HelloStorage()
        if self._encrypters.get(addr):
            self._helloings.pop(addr)
            return
        
        sendersResponseIdentify, sendersChallengeToken, sendersPublicKeyB, sendersHybridKEMPublicKeyB = BytesSplitter.split(
            data,
            SecurePacketElementSize.RESPONSE_IDENTIFY,
            ANY_UNIQUE_RANDOM_BYTES_SIZE,
            SecurePacketElementSize.ML_DSA_65_PUBLIC_KEY,
            SecurePacketElementSize.HYBRID_KEM_PUBLIC_KEY
        )
        try:
            sendersPubKey = HashableMLDSA65PublicKey(sendersPublicKeyB)
        except Exception:
            return
        
        if (pK := self._confirmedAddrsToMLDSA65PublicKeys.get(addr)) and pK == sendersPubKey:
            return
        await self._events.triggerEvent(
            startedEvent := SecureNetStartedToHelloOnRecver(addr, sendersPubKey)
        )
        if startedEvent.canceled:
            self._helloings.pop(addr)
            return

        helloStorage.otherPartyPublicKey = sendersPubKey
        helloStorage.otherPartyHybridKEMPublicKeyBytes = sendersHybridKEMPublicKeyB
        helloStorage.myChallengeToken = os.urandom(ANY_UNIQUE_RANDOM_BYTES_SIZE)
        helloStorage.encrypter = EncrypterOnSecondNode(
            os.urandom(SecurePacketElementSize.ENCRYPTION_SALT),
            startedEvent.encryptSeqWindowSize
        )
        recversHybridKEMCipherText = helloStorage.encrypter.derive(sendersHybridKEMPublicKeyB)

        for _ in range(startedEvent.helloVolume):
            self._fragmentNet.sendTo(
                (
                    itob(PacketFlag.SECURE, SecurePacketElementSize.PACKET_FLAG)
                    +itob(ModeFlag.RESP_HELLO, SecurePacketElementSize.MODE_FLAG)
                    +sendersResponseIdentify
                    +(
                        signEndPart := 
                            helloStorage.myChallengeToken
                            +recversHybridKEMCipherText
                            +helloStorage.encrypter.salt
                    )
                    +await self._signer.sign(sendersChallengeToken+signEndPart)
                ),
                addr
            )

    async def _recvRespHello(self, data:bytes, addr:tuple[str, int]) -> None:
        # for senders
        myResponseIdentify, nextChallengeToken, recversHybridKEMCipherText, aesSalt, recversSigned = BytesSplitter.split(
            data, 
            ANY_UNIQUE_RANDOM_BYTES_SIZE,
            ANY_UNIQUE_RANDOM_BYTES_SIZE,
            SecurePacketElementSize.HYBRID_KEM_CIPHERTEXT,
            SecurePacketElementSize.ENCRYPTION_SALT,
            SecurePacketElementSize.ML_DSA_65_SIGN
        )
        wR:WaitingResponse[tuple[HashableMLDSA65PublicKey, bytes], tuple[bytes, bytes, bytes]] = self._waitingResponses.get(
            (addr, myResponseIdentify)
        )
        if not wR:
            return
        recversPublicKey, previousChallengeToken = wR.otherInfo
        if not await recversPublicKey.verify(
            recversSigned,
            previousChallengeToken+nextChallengeToken+recversHybridKEMCipherText+aesSalt,
        ):
            return
        wR.setResponse(Response((nextChallengeToken, recversHybridKEMCipherText, aesSalt)))

    async def _recvSecondHello(self, data:bytes, addr:tuple[str, int]) -> None:
        # for recvers
        sendersSigned = data

        if not (helloing := self._helloings.get(addr)):
            return
        elif not (
            helloing.otherPartyPublicKey and
            helloing.otherPartyHybridKEMPublicKeyBytes and
            helloing.myChallengeToken and
            helloing.encrypter
        ):
            return
        if not await helloing.otherPartyPublicKey.verify(
            sendersSigned,
            helloing.myChallengeToken+helloing.otherPartyHybridKEMPublicKeyBytes,
        ):
            return

        self._confirmedAddrsToMLDSA65PublicKeys[addr] = helloing.otherPartyPublicKey
        self._encrypters[addr] = helloing.encrypter
        self._helloings.pop(addr, None)

        await self._events.triggerEvent(SecureNetFinishedToHelloOnRecverEvent(addr, SecureNetFinishedToHelloOnRecverEventResult.SUCCESS))
    
    async def _recvMainData(self, data:bytes, addr:tuple[str, int]) -> None:
        if len(data) < SecurePacketElementSize.SEQ:
            return
        seqB = data[:SecurePacketElementSize.SEQ]
        encryptedData = data[SecurePacketElementSize.SEQ:]
        if not (encrypter := self._encrypters.get(addr)):
            return
        data = encrypter.decrypt(encryptedData, btoi(seqB))
        if data is None:
            return
        for handler in self._handlers:
            await handler.handle(data, addr)
    
    async def handle(self, data:bytes, addr:tuple[str, int]) -> None:
        if data.startswith(itob(PacketFlag.SECURE, SecurePacketElementSize.PACKET_FLAG)):
            data = data[SecurePacketElementSize.PACKET_FLAG:]
        if len(data) < SecurePacketElementSize.MODE_FLAG:
            return
        modeFlag = data[:SecurePacketElementSize.MODE_FLAG]
        data = data[SecurePacketElementSize.MODE_FLAG:]
        try:
            modeFlag = ModeFlag(btoi(modeFlag))
        except ValueError:
            return
        
        target = {
            ModeFlag.HELLO: self._recvHello,
            ModeFlag.RESP_HELLO: self._recvRespHello,
            ModeFlag.SECOND_HELLO: self._recvSecondHello,
            ModeFlag.MAIN_DATA: self._recvMainData,
        }.get(modeFlag)
        if not target:
            return
        await target(data, addr)