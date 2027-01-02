import logging
from logging import Handler, Logger

from P4PCore.common.abstract.HasLoop import HasLoop
from P4PCore.core.Net import Net
from P4PCore.core.FragmentNet import FragmentNet
from P4PCore.core.PingPongNet import PingPongNet
from P4PCore.core.SecureNet import SecureNet
from P4PCore.core.UserNet import UserNet
from P4PCore.common.manager.Events import Events
from P4PCore.common.model.Signer import Signer
from P4PCore.core.protocol.Protocol import PacketElementSize, PacketFlag
from P4PCore.common.util.BytesCoverter import itob


class P4PRunner(HasLoop):
    """
    The Runner class is the main class of P4P. It manages the network, events, and other core functionalities.

    Basically, you must start your program with P4PRunner.begin() and end it with P4PRunner.end() (for saving resources and preventing errors).
    """
    def __init__(
        self,
        signer:Signer | None = None,
        loggerHandlers:list[Handler] | None = None,
        magic:bytes=b"P4P7",
        netV4ListeningAddr:tuple[str, int] | None = ("0.0.0.0", 0),
        netV6ListeningAddr:tuple[str, int] | None = ("::", 0),
        netReusePort:bool = False,
        netRcvBufBytes:int = 4 * 1024 * 1024,
        fragmentNetFragmentsMaxSize:int = 1000,
        fragmentNetFragmentsTimeoutSeconds:float = 30,
        fragmentNetMaxFragmentsPerPayload:int = 256,
        fragmentNetMaxPayloadSize:int = 256 * 1024,
        fragmentNetMaxPendingPerAddress:int = 16,
        fragmentNetMaxPendingBytes:int = 8 * 1024 * 1024,
        secureNetHelloingsMaxSize:int = 100,
        secureNetHelloingsTimeoutSeconds:float = 4,
        pingPongNetPingAliveTimeSeconds:float = 5.0,
        pingPongNetPingResponsesStorageMaxSize:int = 1000,
        pingPongNetReuseAliveTimeSeconds:float = 30.0,
        pingPongNetAliveStorageNodesCount:int = 1000,
    ) -> None:
        """
        Create a new instance of P4PRunner.

        :param signer: An optional signer instance. If not provided, a new instance will be created.
        :param loggerHandlers: The logging handlers to assign to loggers created by this runner.
        :param magic: A byte string representing the packet flag. Default is b"P4P7".
        :param netV4ListeningAddr: The IPv4 address for listening packets at Net.
        :param netV6ListeningAddr: The IPv6 address for listening packets at Net.
        :param netReusePort: Bind listening sockets with SO_REUSEPORT to share explicit non-zero ports.
        :param netRcvBufBytes: Receive-buffer size requested with SO_RCVBUF (> 0).
        :param fragmentNetFragmentsMaxSize: The maximum number of incomplete payloads kept for reassembly at FragmentNet (> 0).
        :param fragmentNetFragmentsTimeoutSeconds: The time in seconds after which incomplete payloads are discarded at FragmentNet (> 0).
        :param fragmentNetMaxFragmentsPerPayload: The maximum number of fragments one payload may consist of at FragmentNet (> 0).
        :param fragmentNetMaxPayloadSize: The maximum reassembled payload size in bytes at FragmentNet (> 0).
        :param fragmentNetMaxPendingPerAddress: The maximum number of incomplete payloads kept per source address at FragmentNet (> 0).
        :param fragmentNetMaxPendingBytes: The maximum total bytes buffered across all incomplete payloads at FragmentNet (> 0).
        :param secureNetHelloingsMaxSize: Maximum size of the ongoing hello handshake cache at SecureNet (> 0).
        :param secureNetHelloingsTimeoutSeconds: Timeout in seconds for the hello handshake cache TTL at SecureNet (> 0).
        :param pingPongNetPingAliveTimeSeconds: The time in seconds to wait for ping responses at PingPongNet (> 0).
        :param pingPongNetPingResponsesStorageMaxSize: The maximum size of the waiting responses cache at PingPongNet (> 0).
        :param pingPongNetReuseAliveTimeSeconds: The TTL in seconds for reusing alive node results at PingPongNet (> 0).
        :param pingPongNetAliveStorageNodesCount: The maximum number of stored alive nodes at PingPongNet (> 0).
        :raises ValueError: If any of the parameters are invalid (e.g., non-positive values where positive values are required).
        """

        self._signer:Signer = signer or Signer()
        self._magic:bytes = magic

        self._events:Events = Events()
        self._loggerHandlers:list[Handler] = loggerHandlers or []

        self._net:Net = Net(
            self._events,
            self._magic,
            v4ListeningAddr=netV4ListeningAddr,
            v6ListeningAddr=netV6ListeningAddr,
            reusePort=netReusePort,
            rcvBufBytes=netRcvBufBytes
        )
        self._fragmentNet:FragmentNet = FragmentNet(
            self._net,
            registry=self._net,
            fragmentsMaxSize=fragmentNetFragmentsMaxSize,
            fragmentsTimeoutSeconds=fragmentNetFragmentsTimeoutSeconds,
            maxFragmentsPerPayload=fragmentNetMaxFragmentsPerPayload,
            maxPayloadSize=fragmentNetMaxPayloadSize,
            maxPendingPerAddress=fragmentNetMaxPendingPerAddress,
            maxPendingBytes=fragmentNetMaxPendingBytes
        )
        self._baseUserNet:UserNet = UserNet(PacketElementSize.PACKET_FLAG, registry=self._net)
        self._secureNet:SecureNet = SecureNet(
            self._net,
            self._fragmentNet,
            self._baseUserNet,
            self._signer,
            self.getLogger,
            self._events,
            self._magic,
            secureNetHelloingsMaxSize,
            secureNetHelloingsTimeoutSeconds
        )
        self._fragmentNet.registerHandler(self._secureNet)
        self._pingPongNet:PingPongNet = PingPongNet(
            self._net,
            self._baseUserNet,
            pingAliveTimeSeconds=pingPongNetPingAliveTimeSeconds,
            pingResponsesStorageMaxSize=pingPongNetPingResponsesStorageMaxSize,
            reuseAliveTimeSeconds=pingPongNetReuseAliveTimeSeconds,
            aliveStorageNodesCount=pingPongNetAliveStorageNodesCount
        )

        self._userNet:UserNet = UserNet(PacketElementSize.UUID)
        self._baseUserNet.registerHandler(itob(PacketFlag.USER, PacketElementSize.PACKET_FLAG), self._userNet)
        self._secureUserNet:UserNet = UserNet(PacketElementSize.UUID, registry=self._secureNet)
    @property
    def magic(self) -> bytes:
        """
        A byte string representing the packet flag.
        """
        return self._magic
    @property
    def eventsManager(self) -> Events:
        """
        A manager that maps between event class and handler instances in this instance and its subordinates instances.
        """
        return self._events
    @property
    def signer(self) -> Signer:
        """
        Settings for P4P in this instance and its subordinates instances.
        """
        return self._signer
    @property
    def net(self) -> Net:
        """
        A net instance.
        """
        return self._net
    @property
    def fragmentNet(self) -> FragmentNet:
        """The optional fragmented-datagram layer."""
        return self._fragmentNet
    @property
    def baseUserNet(self) -> UserNet:
        """
        The base net instance for user communications in this instance and its subordinates instances.
        If you want to disable default function for user communications(e.g. SecureNet) or want to put your own function in lower layer, you can use this instance.
        """
        return self._baseUserNet
    @property
    def secureNet(self) -> SecureNet:
        """
        A net instance for secure communications in this instance and its subordinates instances.
        """
        return self._secureNet
    @property
    def pingPongNet(self) -> PingPongNet:
        """
        A net instance for checking if communication is possible in this instance and its subordinates instances.
        """
        return self._pingPongNet
    def getLogger(self, name:str, level:int=logging.INFO) -> Logger:
        """
        Get a logger instance standard of this instnace.
        :param name: The name of the logger to create or retrieve.
        :param level: The logging level to configure for the logger.
        """
        logger = logging.getLogger(name)
        logger.setLevel(level)
        logger.handlers = self._loggerHandlers
        return logger
    @property
    def userNet(self) -> UserNet:
        """
        A net instance for user communications in this instance and its subordinates instances.
        """
        return self._userNet
    @property
    def secureUserNet(self) -> UserNet:
        """
        A net instance for secure user communications in this instance and its subordinates instances.
        """
        return self._secureUserNet
    async def begin(self) -> None:
        """
        Begin the instance's all.
        In most cases, this function should be called at first.
        """
        await self._net.begin()
        await self._pingPongNet.begin()
    async def end(self) -> None:
        """
        End the instance's all.
        In most cases, this function should be called at last.
        """
        await self._pingPongNet.end()
        await self._net.end()
