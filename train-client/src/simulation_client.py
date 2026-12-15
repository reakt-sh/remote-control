
import tcms

from base_client import BaseClient
from globals import *
from app_logger import logger
from tcms import TCMSClient

GATEWAY = "tcp://localhost:5555"

class SimulationClient(BaseClient):
    def __init__(self):
        super().__init__(video_source_front=None, video_source_rear=None, has_motor=False)
        with TCMSClient(GATEWAY) as tcms_client:
            tcms_client.subscribe("VEHICLE_STATE", callback=self.on_vehicle_state)
            tcms_client.sensors.subscribe("front", callback=self.on_front_camera)
            tcms_client.sensors.subscribe("rear", callback=self.on_rear_camera)

    def on_vehicle_state(self, state):
        logger.info(f"SimulationClient received vehicle state: {state}")

    def on_front_camera(self, frame):
        logger.info(f"SimulationClient received front camera frame of size: {len(frame)} bytes")

    def on_rear_camera(self, frame):
        logger.info(f"SimulationClient received rear camera frame of size: {len(frame)} bytes")

    def on_change_direction(self, direction):
        logger.info(f"SimulationClient received change direction command: {direction}")

    def on_power_off(self):
        logger.info("SimulationClient received power off command")

    def on_power_on(self):
        logger.info("SimulationClient received power on command")

    def update_speed(self, speed):
        logger.info(f"SimulationClient received update speed command: {speed} m/s")
