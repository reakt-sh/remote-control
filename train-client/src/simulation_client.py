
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
        self.front_camera_frame_counter = 0
        self.rear_camera_frame_counter = 0
        self.tcms_client = TCMSClient(GATEWAY)
        self.tcms_client.connect()
        self.tcms_client.subscribe("VEHICLE_STATE", callback=self.on_vehicle_state)
        self.tcms_client.sensors.subscribe("front", callback=self.on_front_camera)
        self.tcms_client.sensors.subscribe("rear", callback=self.on_rear_camera)



        if not self.tcms_client.request_control("REMOTE"):
            sys.exit("control denied: " + self.tcms_client.last_reason)
        self.direction = DIRECTION.FORWARD


        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.tcms_client.close)

    def on_vehicle_state(self, state):
        logger.info(f"SimulationClient received vehicle state: {state}")
        if state.get("direction") == "FORWARD":
            self.telemetry.set_direction(DIRECTION.FORWARD)
        elif state.get("direction") == "REVERSE":
            self.telemetry.set_direction(DIRECTION.BACKWARD)
        elif state.get("direction") == "NEUTRAL":
            self.telemetry.set_direction("NEUTRAL")
        else:
            logger.warning(f"SimulationClient received unknown direction: {state.get('direction')}")
            self.telemetry.set_direction("UNKNOWN")

        vehicle_speed = state.get("speed_mps")
        # convert speed from m/s to km/h for telemetry, and absolute value
        if vehicle_speed is not None:
            self.telemetry.set_speed(abs(vehicle_speed * 3.6))


    def on_front_camera(self, frame):
        current_time = int(datetime.datetime.now().timestamp() * 1000)
        self.front_camera_frame_counter += 1
        self.on_encoded_frame(frame_id=self.front_camera_frame_counter, timestamp = current_time, encoded_bytes = frame["data"], camera_type=CAMERA_TYPE.FRONT)

    def on_rear_camera(self, frame):
        self.rear_camera_frame_counter += 1
        current_time = int(datetime.datetime.now().timestamp() * 1000)
        self.on_encoded_frame(frame_id=self.rear_camera_frame_counter, timestamp = current_time, encoded_bytes = frame["data"], camera_type=CAMERA_TYPE.REAR)

    def on_change_direction(self, direction):
        self.direction = direction
        logger.debug(f"SimulationClient received change direction command: {direction}")
        if direction == DIRECTION.FORWARD:
            self.tcms_client.send_command({"speed_mps": 0.1})  # Set speed to 1 m/s forward
        elif direction == DIRECTION.BACKWARD:
            self.tcms_client.send_command({"speed_mps": -0.1})  # Set speed to 1 m/s backward

    def on_power_off(self):
        logger.info("SimulationClient received power off command")

    def on_power_on(self):
        logger.info("SimulationClient received power on command")

    def update_speed(self, speed):
        # first connvert speed from km/h to m/s
        speed_m_s = speed / 3.6
        if self.direction == DIRECTION.BACKWARD:
            speed_m_s = -speed_m_s
        self.tcms_client.send_command({"speed_mps" : speed_m_s})
