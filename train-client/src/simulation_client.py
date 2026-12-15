
from base_client import BaseClient
from globals import *
from app_logger import logger
from tcms import TCMSClient
from PyQt5.QtCore import QCoreApplication
import time

GATEWAY = "tcp://localhost:5555"
# def on_encoded_frame(self, frame_id, timestamp, encoded_bytes, camera_type):

class SimulationClient(BaseClient):
    def __init__(self):
        super().__init__(video_source_front=None, video_source_rear=None, has_motor=False)
        # Keep the TCMS connection alive for the whole lifetime of this client.
        # The previous `with` block closed the connection (and joined the listener
        # threads) as soon as __init__ returned, killing the client after the first
        # vehicle state.
        self.tcms_client = TCMSClient(GATEWAY)
        self.tcms_client.connect()
        self.tcms_client.subscribe("VEHICLE_STATE", callback=self.on_vehicle_state)
        self.tcms_client.sensors.subscribe("front", callback=self.on_front_camera)
        self.tcms_client.sensors.subscribe("rear", callback=self.on_rear_camera)

        self.front_camera_frame_counter = 0
        self.rear_camera_frame_counter = 0

        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.tcms_client.close)

    def on_vehicle_state(self, state):
        logger.info(f"SimulationClient received vehicle state: {state}")

    def on_front_camera(self, frame):
        current_time = int(datetime.datetime.now().timestamp() * 1000)
        self.front_camera_frame_counter += 1
        self.on_encoded_frame(frame_id=self.front_camera_frame_counter, timestamp = current_time, encoded_bytes = frame["data"], camera_type=CAMERA_TYPE.FRONT)

    def on_rear_camera(self, frame):
        self.rear_camera_frame_counter += 1
        current_time = int(datetime.datetime.now().timestamp() * 1000)
        self.on_encoded_frame(frame_id=self.rear_camera_frame_counter, timestamp = current_time, encoded_bytes = frame["data"], camera_type=CAMERA_TYPE.REAR)

    def on_change_direction(self, direction):
        logger.info(f"SimulationClient received change direction command: {direction}")

    def on_power_off(self):
        logger.info("SimulationClient received power off command")

    def on_power_on(self):
        logger.info("SimulationClient received power on command")

    def update_speed(self, speed):
        logger.info(f"SimulationClient received update speed command: {speed} m/s")
