"""MuJoCo camera depth rendering and RealSense-compatible ROS 2 publication."""

from __future__ import annotations

import sys

import mujoco
import numpy as np
from rclpy.node import Node
from rclpy.qos import HistoryPolicy, QoSProfile, ReliabilityPolicy
from sensor_msgs.msg import Image

from sim_config import DepthCameraConfig


class DepthCameraBridge:
    """Render a named MuJoCo camera and publish millimetric 16UC1 depth images."""

    def __init__(
        self,
        node: Node,
        model: mujoco.MjModel,
        data: mujoco.MjData,
        config: DepthCameraConfig,
    ) -> None:
        self._node = node
        self._model = model
        self._data = data
        self._config = config
        self._closed = False

        self._camera_id = mujoco.mj_name2id(
            model, mujoco.mjtObj.mjOBJ_CAMERA, config.camera_name
        )
        if self._camera_id < 0:
            raise ValueError(f"MuJoCo camera not found: {config.camera_name}")

        self._renderer = mujoco.Renderer(
            model, height=config.height, width=config.width
        )
        self._renderer.enable_depth_rendering()

        depth_qos = QoSProfile(
            history=HistoryPolicy.KEEP_LAST,
            depth=1,
            # Compatible with reliable RViz subscribers and best-effort SDK subscribers.
            reliability=ReliabilityPolicy.RELIABLE,
        )
        self._publisher = node.create_publisher(Image, config.topic, depth_qos)
        self._timer = node.create_timer(1.0 / config.frequency_hz, self.publish)

        node.get_logger().info(
            f"Depth camera '{config.camera_name}' publishing {config.width}x"
            f"{config.height} 16UC1 at {config.frequency_hz:g} Hz on {config.topic}"
        )

    def _render_depth(self) -> np.ndarray:
        # Depth and the interactive viewer need different clipping ranges. Save
        # and restore the shared visual map so offscreen rendering cannot clip
        # the viewer's distant terrain or change the user's camera settings.
        previous_znear = self._model.vis.map.znear
        previous_zfar = self._model.vis.map.zfar
        try:
            self._model.vis.map.znear = 0.05 / self._model.stat.extent
            self._model.vis.map.zfar = 10.0 / self._model.stat.extent
            self._renderer.update_scene(self._data, camera=self._camera_id)
            return self._renderer.render()
        finally:
            self._model.vis.map.znear = previous_znear
            self._model.vis.map.zfar = previous_zfar

    @staticmethod
    def _to_millimeters(depth_m: np.ndarray) -> np.ndarray:
        """Match RealSense Z16 quantization; saturate the far plane like far depth."""
        max_uint16 = float(np.iinfo(np.uint16).max)
        depth_mm = np.rint(np.asarray(depth_m, dtype=np.float32) * 1000.0)
        depth_mm = np.nan_to_num(
            depth_mm, nan=0.0, posinf=max_uint16, neginf=0.0
        )
        return np.clip(depth_mm, 0.0, max_uint16).astype(np.uint16)

    def publish(self) -> None:
        """Render the latest physics state without advancing or locking MuJoCo."""
        if self._closed:
            return

        depth_mm = self._to_millimeters(self._render_depth())

        image = Image()
        image.header.stamp = self._node.get_clock().now().to_msg()
        image.header.frame_id = self._config.frame_id
        image.height = self._config.height
        image.width = self._config.width
        image.encoding = "16UC1"
        image.is_bigendian = sys.byteorder == "big"
        image.step = self._config.width * np.dtype(np.uint16).itemsize
        image.data = depth_mm.tobytes(order="C")
        self._publisher.publish(image)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._node.destroy_timer(self._timer)
        self._renderer.close()
