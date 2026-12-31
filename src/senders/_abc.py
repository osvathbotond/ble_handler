from abc import ABC
from abc import abstractmethod

from decoders._abc import Reading


class Sender(ABC):
    @abstractmethod
    def setup(self, config: dict) -> None: ...

    @abstractmethod
    def teardown(self) -> None: ...

    @abstractmethod
    def send_message(self, name: str, settings: dict, reading: Reading) -> None: ...
