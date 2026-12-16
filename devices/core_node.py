from devices.base import Device
from typing import override

from procedures.test_procedure import TestProcedure
from procedures.core_node_procedure import CoreNodeProcedure

class CoreNode(Device):

    def __init__(self, drivers: list[int] = [0]) -> None:
        self.drivers = drivers # NOTE Leaving room here to incorporate remote driver later, not necessary for a while.
        self._procedure = CoreNodeProcedure(drivers)

    @override
    def procedure(self) -> TestProcedure:
        return self._procedure

    @override
    def name(self) -> str:
        return "Core-Node"
    @override
    def test_config_filename(self) -> str:
        return "test_core_node.yaml"

    @override # NOTE Technically doesn't exist for core nodes
    def all_actuators_integer(self) -> int:
        return -1
    @override
    def number_of_actuators(self) -> int:
        return len(self.drivers)
    @override
    def first_actuator(self) -> int:
        return 0
    @override
    def relays(self) -> list[int]:
        return self.drivers

    # Core Nodes talk to their drivers, not to /actuators/actuatorN like the 2-out nodes
    @override
    def single_actuator_resource(self, actuator_num: int = 0) -> str:
        return f'/drivers/{actuator_num}/actuator'
    @override
    def all_actuators_resource(self) -> str:
        return '/drivers/0/actuator'
    @override
    def all_actuators_key(self) -> str:
        return 'pp'
    @override
    def all_actuators_dim_command(self, dim_value: int) -> int:
        return dim_value
    @override
    def dim_resource_key(self, actuator_num: int = 0) -> str:
        return 'pp'
    @override
    def power_resource_key(self, actuator_num: int = 0) -> str:
        return 'cp'
    @override
    def current_resource_key(self, actuator_num: int = 0) -> str:
        return 'cc'
    @override
    def voltage_resource_key(self, actuator_num: int = 0) -> str:
        return 'cv'

    # Features
    @override
    def has_dc_in(self) -> bool:
        return False
    @override
    def supports_bulk_settings(self) -> bool:
        return True
    @override
    def commission_save_wait(self) -> float:
        return 0.0  # The driver saves each setting to flash as it's written ("nvs commit OK" in its console)