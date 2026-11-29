"""Run the LIMO DaBai DC1 color stream for RViz observation."""

import os

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, GroupAction, IncludeLaunchDescription
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import SetParameter
from launch_ros.parameter_descriptions import ParameterValue


def generate_launch_description():
    camera_dir = get_package_share_directory('orbbec_camera')
    return LaunchDescription([
        DeclareLaunchArgument('use_sim_time', default_value='false'),
        GroupAction([
            SetParameter(
                name='use_sim_time',
                value=ParameterValue(LaunchConfiguration('use_sim_time'), value_type=bool)),
            IncludeLaunchDescription(
                PythonLaunchDescriptionSource(
                    os.path.join(camera_dir, 'launch', 'dabai.launch.py')),
                launch_arguments={
                    'camera_name': 'camera',
                    'enable_color': 'true',
                    'enable_depth': 'false',
                    'enable_ir': 'false',
                    'enable_point_cloud': 'false',
                    'enable_colored_point_cloud': 'false',
                    'color_width': '640',
                    'color_height': '480',
                    'color_fps': '10',
                    'color_qos': 'sensor_data',
                    'publish_tf': 'true',
                }.items()),
        ]),
    ])
