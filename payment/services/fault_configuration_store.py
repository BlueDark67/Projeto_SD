from model.fault_configuration import FaultConfiguration


class FaultConfigurationStore:
    """Immutable snapshots, owned and updated on the service's event loop."""

    def __init__(self):
        self._configuration = FaultConfiguration(error_rate=0, delay_seconds=0)

    def snapshot(self) -> FaultConfiguration:
        return self._configuration

    def replace(self, configuration: FaultConfiguration) -> FaultConfiguration:
        # No await: readers cannot observe a partially updated configuration.
        self._configuration = configuration
        return configuration
