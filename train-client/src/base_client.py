from abc import ABC, abstractmethod
import datetime
import statistics
import os
import uuid
import json
import struct
from PyQt5.QtCore import QThread, QDateTime, QTimer
from PyQt5.QtCore import QMetaObject, Qt
from PyQt5.QtCore import QObject
import time

from app_logger import logger
from globals import *
from network_worker_ws import NetworkWorkerWS
from network_worker_quic import NetworkWorkerQUIC
from network_worker_mqtt import NetworkWorkerMqtt
from networkspeed import NetworkSpeed
from telemetry import Telemetry
from sensor.imu import IMU
from encoder import Encoder
from hw_info import HWInfo
from helper import Helper
from cpu_affinity import pin_current_thread
from sntp_client import SntpClient
from ntp_sync_thread import NtpSyncThread
from app_context import AppContext
import threading


"""
# ROS2: configuration and imports
import rclpy
from rclpy.node import Node
from sensor_msgs.msg import CompressedImage
from rclpy.executors import MultiThreadedExecutor, SingleThreadedExecutor
"""

import cv2
import numpy as np

# Fix for metaclass conflict with QObject
class QABCMeta(type(QObject), type(ABC)):
    pass

"""
# ROS2: video capture and processing
class Bridge(Node):
    def __init__(self, frame_callback):
        super().__init__('bridge_node')
        self._frame_callback = frame_callback
        self.create_subscription(CompressedImage, 'frame_ready', self._on_compressed_frame_msg, 10)

    def _on_compressed_frame_msg(self, msg: CompressedImage):
        frame_count, width, height = msg.header.frame_id.split(':')
        if msg.format == "h264":
            self._frame_callback(int(frame_count), bytes(msg.data), int(width), int(height), True)
        elif msg.format == "bgr24":
            np_arr = np.frombuffer(bytes(msg.data), np.uint8).reshape((int(height), int(width), 3))
            self._frame_callback(int(frame_count), np_arr, int(width), int(height), False)
        else:
            np_arr = np.frombuffer(bytes(msg.data), np.uint8)
            frame = cv2.imdecode(np_arr, cv2.IMREAD_COLOR)
            self._frame_callback(int(frame_count), frame, int(width), int(height), False)
"""
class BaseClient(ABC, metaclass=QABCMeta):
    def __init__(self, video_source_front, video_source_rear, has_motor=False):
        super().__init__()
        self.appcontext = AppContext()
        self.appcontext.train_client_id = self.initialize_train_client_id()
        self.appcontext.latency_command_output_file = self.create_dump_file_for_latency(LATENCY_DUMP)
        self.appcontext.latency_keepalive_output_file = self.create_dump_file_for_latency(LATENCY_KEEPALIVE_DUMP)
        self.appcontext.train_ntp_offset_output_file = self.create_dump_file_for_latency(TRAIN_NTP_OFFSET_DUMP)
        self.appcontext.remote_ntp_offset_output_file = self.create_dump_file_for_latency(REMOTE_NTP_OFFSET_DUMP)

        self.helper = Helper()
        self.device_mac = self.helper.get_device_mac()

        # FPS calculation variables (per camera type)
        self.last_few_frame_ids = {}  # dict[camera_type -> list[(frame_id, timestamp_ms)]]
        self.show_capture_frame_log = True

        self.has_motor = has_motor
        self.write_to_file = True
        self.is_capturing = True
        self.is_sending = False
        self.target_speed = 0
        self._running = True

        # Keepalive timer for safety
        self.keepalive_timer = QTimer()
        self.keepalive_timer.setInterval(2000)  # 2 seconds
        self.keepalive_timer.setSingleShot(True)
        self.keepalive_timer.timeout.connect(self.on_keepalive_timeout)

        # Initialize components
        self.telemetry = Telemetry(self.appcontext.train_client_id)
        self.telemetry.telemetry_ready.connect(self.on_telemetry_data)
        self.telemetry.start()

        self.imu = IMU()
        self.encoder = Encoder()
        self.init_network()
        self.create_dump_file()
        self.hw_info = HWInfo()
        # self.hw_info_generator_timer = QTimer()
        # self.hw_info_generator_timer.timeout.connect(self.generate_hw_info)
        # self.hw_info_generator_timer.start(1000)  # every 1 seconds

        if video_source_front is not None:
            self.video_source_front = video_source_front
            self.video_source_front.init_capture()
            self.video_source_front.frame_ready.connect(self.on_new_frame)

        if video_source_rear is not None:
            self.video_source_rear = video_source_rear
            self.video_source_rear.init_capture()
            self.video_source_rear.frame_ready.connect(self.on_new_frame)

        """
        # ROS2: Initialize node
        self.bridge = Bridge(frame_callback=self.on_new_frame)

        self.video_source_executor = SingleThreadedExecutor()
        self.video_source_executor.add_node(self.video_source_front)
        threading.Thread(target=self.video_source_executor.spin, daemon=True).start()

        self.bridge_executor = SingleThreadedExecutor()
        self.bridge_executor.add_node(self.bridge)
        threading.Thread(target=self.bridge_executor.spin, daemon=True).start()

        # self.video_source.stop()
        # self.video_source.destroy_node()
        # rclpy.shutdown()
        """

        self.imu.imu_ready.connect(self.on_imu_data)
        self.encoder.encode_ready.connect(self.on_encoded_frame)
        self.imu.start()
        self.send_keepalive_packets()

        self.sntp_client = SntpClient()
        self.ntp_sync_thread = NtpSyncThread(self.sntp_client, "pool.ntp.org")
        self.ntp_sync_thread.finished.connect(self.on_ntp_result)
        self.ntp_sync_thread.start()

    def generate_hw_info(self):
        self.hw_info.get_hw_info(write_to_file=True)

    def switch_video_source(self, new_source):
        try:
            # Stop the old source's timer/capture and shut down its executor
            try:
                self.video_source.stop()
            except Exception as e:
                logger.warning(f"Error stopping old video source: {e}")

            """
            # ROS2: Shutdown old executors and destroy old nodes
            try:
                self.video_source_executor.shutdown(timeout_sec=1.0)
            except Exception as e:
                logger.warning(f"Error shutting down old video source executor: {e}")

            try:
                self.video_source.destroy_node()
            except Exception as e:
                logger.warning(f"Error destroying old video source node: {e}")
            """

            # Apply current direction & speed to new source before starting
            if hasattr(new_source, 'set_direction'):
                try:
                    new_source.set_direction(DIRECTION.FORWARD)
                except Exception:
                    pass
            if hasattr(new_source, 'set_speed'):
                try:
                    new_source.set_speed(self.target_speed)
                except Exception:
                    pass

            # Start the new source
            self.video_source = new_source
            self.video_source.frame_ready.connect(self.on_new_frame)
            if self.is_capturing:
                self.video_source.init_capture()

            """
            # ROS2: Start new executor for the new video source
            self.video_source_executor = SingleThreadedExecutor()
            self.video_source_executor.add_node(self.video_source)
            threading.Thread(target=self.video_source_executor.spin, daemon=True).start()
            """

            self.log_message(f"Video source switched to {new_source.__class__.__name__}")
        except Exception as e:
            self.log_message(f"Failed to switch video source: {e}")

    def initialize_train_client_id(self):
        client_id = str(uuid.uuid4())
        logger.info(f"TrainClient ID initialized: {client_id}")
        return client_id

    def create_dump_file(self):
        timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        dump_dir = os.path.dirname(H264_DUMP)
        if dump_dir and not os.path.exists(dump_dir):
            os.makedirs(dump_dir, exist_ok=True)
        output_filename_front = f"{H264_DUMP}_front_{timestamp}.h264"
        output_filename_rear = f"{H264_DUMP}_rear_{timestamp}.h264"
        self.output_file_front = open(output_filename_front, 'wb')
        self.output_file_rear = open(output_filename_rear, 'wb')

    def create_dump_file_for_latency(self, file_prefix):
        dump_dir = os.path.dirname(file_prefix)
        if dump_dir and not os.path.exists(dump_dir):
            os.makedirs(dump_dir, exist_ok=True)

        time_suffix = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        output_filename = f"{file_prefix}_{time_suffix}.log"


        # create a new file only if it doesn't exist
        output_file = None
        if not os.path.exists(output_filename):
            output_file = open(output_filename, 'w')
        else:
            output_file = open(output_filename, 'a')
        return output_file

    def init_network(self):
        # WebSocket
        self.network_worker_ws = NetworkWorkerWS(self.appcontext.train_client_id)
        self.network_worker_ws.recieved_data.connect(self.on_new_command)
        self.network_worker_ws.start()

        # QUIC
        self.network_worker_quic = NetworkWorkerQUIC(self.appcontext.train_client_id)
        self.network_worker_quic.connection_established.connect(self.on_quic_connected)
        self.network_worker_quic.connection_failed.connect(self.on_quic_failed)
        self.network_worker_quic.connection_closed.connect(self.on_quic_closed)
        self.network_worker_quic.stream_data.connect(self.on_data_received_quic)
        self.network_worker_quic.start()

        # MQTT
        self.network_worker_mqtt = NetworkWorkerMqtt(self.appcontext.train_client_id, self.on_mqtt_message_received)

        self.networkspeed = NetworkSpeed(duration=5)
        self.networkspeed.speed_calculated.connect(self.on_network_speed_calculated)




    def on_network_speed_calculated(self, data):
        logger.info(
            f"Network speed calculated - Download: {data['download_speed']:.2f} Mbps, "
            f"Upload: {data['upload_speed']:.2f} Mbps"
        )
        self.telemetry.set_network_speed(data['download_speed'], data['upload_speed'], data['jitter'], data['ping'])

    def on_ntp_result(self, result):
        if result.is_success:
            logger.info(f"NTP sync from {result.server_used} via {result.network_connection} - Offset: {result.offset_ms:.2f} ms, RTT: {result.round_trip_delay_ms:.2f} ms")
        else:
            logger.warning(f"NTP sync from {result.server_used} via {result.network_connection} failed: {result.error_message}")
            return

        payload = {
            "device_mac": self.device_mac,
            "client_type": "train",
            "timestamp_ms": result.timestamp_ms,
            "offset_ms": result.offset_ms,
            "round_trip_delay_ms": result.round_trip_delay_ms,
            "server_used": result.server_used,
            "is_success": result.is_success,
            "error_message": result.error_message,
            "network_connection": result.network_connection,
        }
        data = json.dumps(payload).encode('utf-8')
        self.network_worker_mqtt.send_data(data, MQTT_TOPICS.CLOCK_TRAIN)

    def on_mqtt_message_received(self, topic, payload):
        # Runs on the paho network thread
        # logger.info(f"MQTT message received on {topic}: {payload.decode('utf-8', errors='replace')}")
        if topic == MQTT_TOPICS.CLOCK_TRAIN:
            try:
                message = json.loads(payload.decode('utf-8'))
                logger.info(f"MQTT CLOCK_TRAIN message received: {message}")
                self.appcontext.train_ntp_offset_samples.append(message.get('offset_ms'))
                if len(self.appcontext.train_ntp_offset_samples) > self.appcontext.offset_history_max_size:
                    self.appcontext.train_ntp_offset_samples.pop(0)
                self.appcontext.train_ntp_offset = statistics.median(self.appcontext.train_ntp_offset_samples)
                self.appcontext.train_ntp_offset_output_file.write(json.dumps(message) + "\n")
                self.appcontext.train_ntp_offset_output_file.flush()
            except json.JSONDecodeError as e:
                logger.error(f"Failed to decode MQTT CLOCK_TRAIN message: {e}. Payload: {payload}")
        elif topic == MQTT_TOPICS.CLOCK_RC:
            try:
                message = json.loads(payload.decode('utf-8'))
                logger.info(f"MQTT CLOCK_RC message received: {message}")
                self.appcontext.remote_control_ntp_offset_samples.append(message.get('offset_ms'))
                if len(self.appcontext.remote_control_ntp_offset_samples) > self.appcontext.offset_history_max_size:
                    self.appcontext.remote_control_ntp_offset_samples.pop(0)
                self.appcontext.remote_control_ntp_offset = statistics.median(self.appcontext.remote_control_ntp_offset_samples)
                self.appcontext.remote_ntp_offset_output_file.write(json.dumps(message) + "\n")
                self.appcontext.remote_ntp_offset_output_file.flush()
            except json.JSONDecodeError as e:
                logger.error(f"Failed to decode MQTT CLOCK_RC message: {e}. Payload: {payload}")

    def on_quic_connected(self):
        logger.info("QUIC connection established")

    def on_quic_failed(self, error):
        logger.error(f"QUIC connection failed: {error}")

    def on_quic_closed(self):
        logger.info("QUIC connection closed")
        self.stop_train_operations()

    def on_keepalive_timeout(self):
        logger.warning("Keepalive timer expired: No keepalive received in 2 seconds. Going to safe state.")
        self.stop_train_operations()
        # Optionally, add any additional safe state logic here
        # For example, notify user/UI, log, etc.

    def on_data_received_quic(self, data):
        try:
            packet_type = data[0]
            payload = data[1:]
            if packet_type == PACKET_TYPE.COMMAND:
                self.on_new_command(payload)
            elif packet_type == PACKET_TYPE.MAP_CONNECT:
                ## Map CONNECT received: data =  b'{"type": "mapping_connect", "remote_control_id": "44ffefc5-878e-4558-b846-37a3acdfd8af"}'
                try:
                    remote_control_id = json.loads(payload.decode('utf-8')).get('remote_control_id')
                    self.appcontext.connected_remote_control_ids.add(remote_control_id)
                    logger.info(f"Map CONNECT received from remote control ID: {remote_control_id}")
                    # Reset samples for this remote and start RTT measurement
                    self.appcontext.clock_offset_samples[remote_control_id] = []
                    self.send_rtt_packets(remote_control_id)
                    self.hw_info.notify_new_remote_control_connected(remote_control_id)

                    # Start keepalive timer on connect
                    self.keepalive_timer.start()
                    logger.info("Keepalive timer started (on map_connect)")
                except json.JSONDecodeError as e:
                    logger.error(f"Failed to parse map_connect JSON: {e}")

                if not self.is_sending:
                    self.toggle_sending()
            elif packet_type == PACKET_TYPE.MAP_DISCONNECT:
                try:
                    remote_control_id = json.loads(payload.decode('utf-8')).get('remote_control_id')
                    logger.warning(f"Map DISCONNECT received from remote control ID: {remote_control_id}")
                    if remote_control_id in self.appcontext.connected_remote_control_ids:
                        self.appcontext.connected_remote_control_ids.remove(remote_control_id)
                        logger.info(f"Remote control ID {remote_control_id} removed from connected set due to DISCONNECT")
                    else:
                        logger.warning(f"Received map_disconnect for unknown remote control ID: {remote_control_id}")

                    self.stop_train_operations()

                    # Stop keepalive timer and go to safe state
                    if self.keepalive_timer.isActive():
                        QMetaObject.invokeMethod(self.keepalive_timer, "stop", Qt.QueuedConnection)
                        logger.info("Keepalive timer stopped (on map_disconnect)")
                except json.JSONDecodeError as e:
                    logger.error(f"Failed to parse map_disconnect JSON: {e}")

                if self.is_sending:
                    self.toggle_sending()
            elif packet_type == PACKET_TYPE.RTT_TRAIN:
                try:
                    jsonString = payload.decode('utf-8')
                    jsonData = json.loads(jsonString)

                    # Extract timestamps
                    remote_control_timestamp = jsonData.get('remote_control_timestamp', 0)
                    train_timestamp_sent = jsonData.get('train_timestamp', 0)
                    current_time = int(datetime.datetime.now().timestamp() * 1000)
                    remote_control_id = jsonData.get('remote_control_id')

                    # Calculate RTT (Round Trip Time)
                    rtt = current_time - train_timestamp_sent

                    # Calculate clock offset
                    # Clock offset = remote_time - local_time (at the midpoint of RTT)
                    # Approximation: remote_control_timestamp was captured at roughly (train_timestamp_sent + rtt/2)
                    clock_offset = remote_control_timestamp - (train_timestamp_sent + rtt / 2)

                    # Collect offset samples per remote and compute average after N samples
                    samples = self.appcontext.clock_offset_samples.setdefault(remote_control_id, [])
                    samples.append(clock_offset)

                    logger.info(
                        f"RTT packet received - "
                        f"RTT: {rtt}ms, "
                        f"Clock Offset sample: {clock_offset:.2f}ms, "
                        f"Sample count for {remote_control_id}: {len(samples)}/{self.appcontext.number_of_rtt_packets}, "
                        f"Remote timestamp: {remote_control_timestamp}, "
                        f"Train timestamp sent: {train_timestamp_sent}, "
                        f"Current time: {current_time}"
                    )

                    if len(samples) >= self.appcontext.number_of_rtt_packets:
                        avg_offset = sum(samples[:self.appcontext.number_of_rtt_packets]) / self.appcontext.number_of_rtt_packets
                        avg_offset = round(avg_offset)
                        self.appcontext.clock_offsets[remote_control_id] = avg_offset
                        self.appcontext.clock_offset_calculated = True
                        logger.info(
                            f"Clock offset established for {remote_control_id}: {avg_offset:.2f}ms "
                            f"(averaged over {self.appcontext.number_of_rtt_packets} RTT samples)"
                        )
                        # Reset samples to avoid unbounded growth; new ACK can re-initiate measurement
                        self.appcontext.clock_offset_samples[remote_control_id] = []
                except json.JSONDecodeError as e:
                    logger.error(f"Failed to parse rtt_train JSON: {e}")
            elif packet_type == PACKET_TYPE.KEEPALIVE:
                try:
                    message = json.loads(payload.decode('utf-8'))
                    remote_control_id = message.get('remote_control_id', 0)
                    latency = self.calculate_latency(remote_control_id, message.get('remote_control_timestamp', 0))

                    # Reset keepalive timer on every keepalive packet
                    #self.keepalive_timer.start()
                    QMetaObject.invokeMethod(self.keepalive_timer, "start", Qt.QueuedConnection)

                    if latency is not None:
                        latency_log_entry = {
                            "remote_control_id": remote_control_id,
                            "latency": latency,
                            "created_at": message.get('remote_control_timestamp', 0),
                            "received_at": int(datetime.datetime.now().timestamp() * 1000),
                            "size" : len(payload),
                            "sequence" : message.get('sequence', None),
                        }
                        self.appcontext.latency_keepalive_output_file.write(json.dumps(latency_log_entry) + "\n")
                        self.appcontext.latency_keepalive_output_file.flush()
                except json.JSONDecodeError as e:
                    logger.error(f"Failed to parse keepalive JSON: {e}")
            elif packet_type == PACKET_TYPE.RTT:
                try:
                    # just modify event data with current timestamp
                    rtt_data = json.loads(payload.decode('utf-8'))
                    rtt_data["train_timestamp"] = self.helper.get_timestamp()
                    rtt_packet = json.dumps(rtt_data).encode('utf-8')
                    rtt_packet = struct.pack("B", PACKET_TYPE.RTT) + rtt_packet
                    rtt_packet = self.helper.get_length_prefixed_packet(rtt_packet)
                    self.network_worker_quic.enqueue_stream_packet(rtt_packet)
                except json.JSONDecodeError as e:
                    logger.error(f"Failed to parse rtt JSON: {e}")
            elif packet_type == PACKET_TYPE.CONNECT_RESPONSE:
                logger.info(f"Received connect response from server, data = {data}")
            else:
                logger.warning(f"Invalid process command with packet type = {packet_type}, data: {data}")
        except Exception as e:
            logger.warning("There is no packet type in the received data")


    def send_rtt_packets(self, remote_control_id):
        """Send RTT packets with delays using QTimer to avoid blocking."""
        def send_packet(packet_index):
            rtt_train_packet = {
                "type": "rtt_train",
                "remote_control_timestamp": 0,
                "remote_control_id": remote_control_id,
                "train_timestamp": self.helper.get_timestamp(),
            }
            rtt_train_packet = json.dumps(rtt_train_packet).encode('utf-8')
            rtt_train_packet = struct.pack("B", PACKET_TYPE.RTT_TRAIN) + rtt_train_packet
            rtt_train_packet = self.helper.get_length_prefixed_packet(rtt_train_packet)

            self.network_worker_quic.enqueue_stream_packet(rtt_train_packet)
            logger.debug(f"Sent RTT packet {packet_index + 1}/{self.appcontext.number_of_rtt_packets} to {remote_control_id}")

        def _sender():
            pin_current_thread({2})
            time.sleep(2.0)  # initial 2000ms delay
            for i in range(self.appcontext.number_of_rtt_packets):
                send_packet(i)
                time.sleep(0.2)  # 200ms between packets

        threading.Thread(target=_sender, daemon=True, name="RTTSender").start()

    def send_keepalive_packets(self):
        def send_packet():
            keepalive_packet = {
                "type": "keepalive",
                "protocol": "quic",
                "train_id": self.appcontext.train_client_id,
                "timestamp": self.helper.get_timestamp(),
                "sequence": self.appcontext.keepalive_sequence,
            }

            # Increment the sequence for next time
            self.appcontext.keepalive_sequence += 1

            keepalive_packet = json.dumps(keepalive_packet).encode('utf-8')
            keepalive_packet = struct.pack("B", PACKET_TYPE.KEEPALIVE) + keepalive_packet
            keepalive_packet = self.helper.get_length_prefixed_packet(keepalive_packet)

            self.network_worker_quic.enqueue_stream_packet(keepalive_packet)
            logger.debug(f"Sent keepalive packet with sequence {self.appcontext.keepalive_sequence}")

        def _sender():
            pin_current_thread({2})
            while True:
                send_packet()
                time.sleep(10)

        threading.Thread(target=_sender, daemon=True, name="KeepaliveSender").start()


    def calculate_latency(self, remote_control_id, remote_timestamp):
        current_time = int(datetime.datetime.now().timestamp() * 1000)
        if self.appcontext.train_ntp_offset is not None and self.appcontext.remote_control_ntp_offset is not None:
            # If both NTP offsets are available, calculate latency using adjusted timestamps
            train_time = current_time + self.appcontext.train_ntp_offset
            remote_time = remote_timestamp + self.appcontext.remote_control_ntp_offset
            latency = train_time - remote_time
            return latency


        # Otherwise, if NTP offsets are not available, use clock offset if available
        # Check if clock offset has been calculated for this remote control
        if remote_control_id not in self.appcontext.clock_offsets:
            logger.warning(f"Clock offset not available for remote_control_id: {remote_control_id}. Cannot calculate accurate latency. Clock offsets: {self.appcontext.clock_offsets}")
            return None

        # Adjust remote timestamp to local time by subtracting clock offset
        # Clock offset = remote_time - local_time, so local_time = remote_time - clock_offset
        adjusted_remote_time = remote_timestamp - self.appcontext.clock_offsets[remote_control_id]
        # Latency = current_time - adjusted_remote_time
        latency = current_time - adjusted_remote_time
        return latency

    def on_webrtc_connected(self):
        logger.info("WebRTC connection established")

    def on_webrtc_failed(self, error):
        logger.error(f"WebRTC connection failed: {error}")

    def on_webrtc_closed(self):
        logger.info("WebRTC connection closed")

    def on_data_received_webrtc(self, data):
        logger.debug(f"WebRTC data received: {len(data)} bytes")

    def on_new_command(self, payload):
        try:
            message = json.loads(payload.decode('utf-8'))
            remote_control_id = message.get('remote_control_id', "unknown")
            latency = self.calculate_latency(remote_control_id, message.get('remote_control_timestamp', 0))

            if latency is not None:
                logger.info(f"Received command: {message} with latency: {latency}ms")
                latency_log_entry = None
                if self.appcontext.train_ntp_offset is None or self.appcontext.remote_control_ntp_offset is None:
                    latency_log_entry = {
                        "remote_control_id": remote_control_id,
                        "train_id": self.appcontext.train_client_id,
                        "command_id": message.get("command_id"),
                        "instruction": message['instruction'],
                        "remote_control_timestamp": message.get('remote_control_timestamp', 0),
                        "train_timestamp": int(datetime.datetime.now().timestamp() * 1000),
                        "clock_offset": self.appcontext.clock_offsets[remote_control_id],
                        "latency": latency,
                        "size" : len(payload),
                        "target_speed": message.get('target_speed', None),
                        "direction": message.get('direction', None),
                        "quality": message.get('quality', None),
                    }
                else:
                    latency_log_entry = {
                        "remote_control_id": remote_control_id,
                        "train_id": self.appcontext.train_client_id,
                        "command_id": message.get("command_id"),
                        "instruction": message['instruction'],
                        "remote_control_timestamp": message.get('remote_control_timestamp', 0),
                        "remote_control_ntp_offset": self.appcontext.remote_control_ntp_offset,
                        "train_timestamp": int(datetime.datetime.now().timestamp() * 1000),
                        "train_ntp_offset": self.appcontext.train_ntp_offset,
                        "latency": latency,
                        "size" : len(payload),
                        "target_speed": message.get('target_speed', None),
                        "direction": message.get('direction', None),
                        "quality": message.get('quality', None),
                    }
                self.appcontext.latency_command_output_file.write(json.dumps(latency_log_entry) + "\n")
                self.appcontext.latency_command_output_file.flush()
                self.network_worker_mqtt.send_data(json.dumps(latency_log_entry).encode('utf-8'), MQTT_TOPICS.COMMAND_LATENCY)

            else:
                logger.info(f"Received command: {message} (latency not available - clock not synchronized)")

            if message['instruction'] == 'CHANGE_TARGET_SPEED':
                self.target_speed = message['target_speed']
                self.update_speed(self.target_speed)
            elif message['instruction'] == 'POWER_ON':
                self.telemetry.set_status(TRAIN_STATUS.POWER_ON)
                self.target_speed = max(self.target_speed, MAX_SPEED)
                self.on_power_on()
            elif message['instruction'] == 'POWER_OFF':
                self.telemetry.set_status(TRAIN_STATUS.POWER_OFF)
                self.target_speed = 0
                self.on_power_off()
            elif message['instruction'] == 'CHANGE_DIRECTION':
                direction = message.get('direction')
                if direction in (DIRECTION.FORWARD, DIRECTION.BACKWARD):
                    self.on_change_direction(direction)
                else:
                    logger.warning(f"Unknown direction: {direction}")
            elif message['instruction'] == 'CALCULATE_NETWORK_SPEED':
                self.networkspeed.start()
            elif message['instruction'] == 'HEADLIGHT_ON':
                self.on_headlight_on()
            elif message['instruction'] == 'HEADLIGHT_OFF':
                self.on_headlight_off()
            elif message['instruction'] == 'HORN_ON':
                self.on_horn_on()
            elif message['instruction'] == 'HORN_OFF':
                self.on_horn_off()
            elif message['instruction'] == 'CHANGE_VIDEO_QUALITY':
                video_quality = message.get('quality')
                logger.info(f"Video quality is changing to {video_quality}")
                if video_quality ==  "low":
                    logger.info(f"Setting encoder bitrate to LOW_BITRATE: {LOW_BITRATE}")
                    self.encoder.set_bitrate(LOW_BITRATE)
                elif video_quality == "medium":
                    logger.info(f"Setting encoder bitrate to MEDIUM_BITRATE: {MEDIUM_BITRATE}")
                    self.encoder.set_bitrate(MEDIUM_BITRATE)
                elif video_quality == "high":
                    logger.info(f"Setting encoder bitrate to HIGH_BITRATE: {HIGH_BITRATE}")
                    self.encoder.set_bitrate(HIGH_BITRATE)
                else:
                    logger.warning(f"Unknown video quality: {video_quality}")
            elif message['instruction'] == 'SWITCH_PROTOCOL':
                protocol = message.get('protocol', '').upper()
                if protocol in ['WEBSOCKET', 'QUIC', 'WEBRTC']:
                    self.switch_protocol(protocol)
                else:
                    logger.warning(f"Unknown protocol: {protocol}")
            else:
                logger.warning(f"Unknown instruction: {message['instruction']}")
        except json.JSONDecodeError as e:
            logger.error(f"Failed to decode command message: {e}. Payload: {payload}")
        except UnicodeDecodeError as e:
            logger.error(f"Failed to decode payload as UTF-8: {e}. Payload: {payload}")
        except KeyError as e:
            logger.error(f"Missing required field in command message: {e}. Message: {message if 'message' in locals() else 'N/A'}")
        except Exception as e:
            logger.error(f"Unexpected error processing command: {e}. Payload: {payload}")

    def on_new_frame(self, frame_id, frame, width, height, is_encoded, camera_type):
        self.encoder.enqueue_frame(frame_id, frame, width, height, is_encoded, camera_type)
        logger.debug(f"FrameID: {frame_id}, Width: {width}, Height: {height}, Camera: {camera_type}, Encoded: {is_encoded}, thread name: {threading.current_thread().name}")

        # calculate continuous FPS per camera
        # frames = self.last_few_frame_ids.setdefault(camera_type, [])
        # frames.append((frame_id, int(datetime.datetime.now().timestamp() * 1000)))
        # while True:
        #     first_frame_time = frames[0][1]
        #     last_frame_time = frames[-1][1]
        #     if last_frame_time - first_frame_time > 1000:
        #         frames.pop(0)
        #     else:
        #         break
        # current_fps = len(frames)
        # if self.show_capture_frame_log and frame_id % 30 == 0:
        #     logger.debug(f"FrameID: {frame_id}, FPS: {current_fps}, Width: {width}, Height: {height}, Camera: {camera_type}")

    def on_telemetry_data(self, data):
        if self.is_sending:
            packet_data = json.dumps(data).encode('utf-8')
            packet = struct.pack("B", PACKET_TYPE.TELEMETRY) + packet_data
            # Send telemetry on all active connections
            # self.network_worker_quic.enqueue_stream_packet(packet)
            # self.network_worker_ws.enqueue_packet(packet)
            self.network_worker_mqtt.send_data(packet_data, MQTT_TOPICS.TELEMETRY)

    def on_imu_data(self, data):
        pass

    def on_encoded_frame(self, frame_id, timestamp, encoded_bytes, camera_type):
        try:
            if self.write_to_file:
                if camera_type == CAMERA_TYPE.FRONT:
                    self.output_file_front.write(encoded_bytes)
                    self.output_file_front.flush()
                elif camera_type == CAMERA_TYPE.REAR:
                    self.output_file_rear.write(encoded_bytes)
                    self.output_file_rear.flush()
            if self.is_sending:
                # Send the encoded frame over the network
                self.network_worker_quic.enqueue_frame(frame_id, timestamp, encoded_bytes, camera_type)
                self.telemetry.notify_new_frame_processed()
        except Exception as e:
            logger.error(f"Error writing on_encoded_frame: {e}")

    def toggle_capture(self):
        self.is_capturing = not self.is_capturing
        if self.is_capturing:
            self.video_source_front.init_capture()
            self.video_source_rear.init_capture()
            self.telemetry.start()
            self.imu.start()
            self.log_message("Capture started - camera active")
        else:
            self.video_source_front.stop()
            self.video_source_rear.stop()
            self.telemetry.stop()
            self.imu.stop()
            self.log_message("Capture stopped - camera released")

    def toggle_sending(self):
        self.is_sending = not self.is_sending
        self.log_message(f"Sending {'enabled' if self.is_sending else 'disabled'}")

    def toggle_write_to_file(self):
        self.write_to_file = not self.write_to_file
        self.log_message(f"Write to file {'enabled' if self.write_to_file else 'disabled'}")

    def log_message(self, message):
        timestamp = QDateTime.currentDateTime().toString("[hh:mm:ss.zzz]")
        # logger.info(f"{timestamp} {message}")

    def send_error_message(self, error_code: str):
        error_msg_packet = {
            "type": "error_message",
            "error_code": error_code,
        }
        error_msg_packet = json.dumps(error_msg_packet).encode('utf-8')
        error_msg_packet = struct.pack("B", PACKET_TYPE.ERROR_MSG) + error_msg_packet
        error_msg_packet = self.helper.get_length_prefixed_packet(error_msg_packet)

        self.network_worker_quic.enqueue_stream_packet(error_msg_packet)
        logger.info(f"Sent error message packet with error_code: {error_code}")

    def stop_train_operations(self):
        self.on_horn_off()
        self.on_headlight_off()

        self.target_speed = 0
        self.on_power_off()
        logger.warning("Train operations stopped due to safety concerns (keepalive timeout or RC disconnect).")


    def close(self):
        self._running = False
        self.video_source_front.stop()
        self.video_source_rear.stop()
        self.telemetry.stop()
        self.encoder.close()
        self.ntp_sync_thread.stop()
        self.network_worker_ws.stop()
        self.network_worker_quic.stop()
        self.output_file_front.close()
        self.output_file_rear.close()
        self.appcontext.close_output_files()
        # self.hw_info_generator_timer.stop()

        logger.info("BaseClient closed.")

    @abstractmethod
    def update_speed(self, speed):
        pass

    @abstractmethod
    def on_power_on(self):
        pass

    @abstractmethod
    def on_power_off(self):
        pass

    @abstractmethod
    def on_change_direction(self, direction):
        pass