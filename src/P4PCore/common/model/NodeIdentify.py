from dataclasses import dataclass
from P4PCore.common.model.HashableMLDSA65PublicKey import HashableMLDSA65PublicKey

@dataclass(frozen=True, kw_only=True)
class NodeIdentify:
    """
    Identify a node by address and MLDSA65 public key.
    """
    ip:str
    port:int
    publicKey:HashableMLDSA65PublicKey
    def __hash__(self) -> int:
        return hash((self.ip, self.port, self.publicKey.publicKeyBytes))
    def __eq__(self, obj:"NodeIdentify") -> bool:
        if not isinstance(obj, NodeIdentify):
            return NotImplemented
        return (
            self.ip == obj.ip and
            self.port == obj.port and
            self.publicKey.publicKeyBytes == obj.publicKey.publicKeyBytes
        )
    @property
    def addr(self) -> tuple[str, int]:
        """
        A tuple of the IP addr and port.
        """
        return self.ip, self.port
