from model.fault_configuration import FaultConfiguration


class FaultConfigurationStore:
    """Immutable snapshots, owned and updated on the service's event loop."""

    def __init__(self):
        self._configuration = FaultConfiguration(error_rate=0, delay_seconds=0)
        self._declines = 0

    def snapshot(self) -> FaultConfiguration:
        return self._configuration

    def replace(self, configuration: FaultConfiguration, declines: int = 0) -> FaultConfiguration:
        # No await: readers cannot observe a partially updated configuration.
        self._configuration = configuration
        self._declines = declines
        return configuration

    def take_decline(self) -> bool:
        if self._declines == 0:
            return False
        self._declines -= 1
        return True
