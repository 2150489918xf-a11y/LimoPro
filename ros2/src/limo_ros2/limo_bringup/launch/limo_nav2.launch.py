import os

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.actions import IncludeLaunchDescription
from launch.actions import GroupAction
from launch.conditions import IfCondition
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node


def generate_launch_description():
    limo_bringup_dir = get_package_share_directory('limo_bringup')
    nav2_bringup_dir = get_package_share_directory('nav2_bringup')
    telemetry_dir = get_package_share_directory('limo_telemetry')

    use_sim_time = LaunchConfiguration('use_sim_time', default='false')
    map_yaml_path = LaunchConfiguration('map',default=os.path.join(limo_bringup_dir,'maps','map1021.yaml'))
    nav2_param_path = LaunchConfiguration('params_file',default=os.path.join(limo_bringup_dir,'param','nav2.yaml'))

    rviz_config_dir = LaunchConfiguration(
        'rviz_config', default=os.path.join(telemetry_dir, 'rviz', 'navigation.rviz'))

    return LaunchDescription([
        DeclareLaunchArgument('use_sim_time',default_value=use_sim_time,description='Use simulation (Gazebo) clock if true'),
        DeclareLaunchArgument('map',default_value=map_yaml_path,description='Full path to map file to load'),
        DeclareLaunchArgument('params_file',default_value=nav2_param_path,description='Full path to param file to load'),
        DeclareLaunchArgument('use_camera', default_value='true',
                             description='Start the DaBai color camera for the RViz Camera display'),
        DeclareLaunchArgument('use_telemetry', default_value='true',
                             description='Show read-only speed and chassis telemetry'),
        DeclareLaunchArgument('telemetry_params_file', default_value=os.path.join(
            telemetry_dir, 'config', 'telemetry.yaml')),
        DeclareLaunchArgument('rviz_config', default_value=rviz_config_dir,
                             description='RViz configuration with telemetry and camera views'),

        GroupAction(
            condition=IfCondition(LaunchConfiguration('use_camera')),
            actions=[IncludeLaunchDescription(
                PythonLaunchDescriptionSource(os.path.join(
                    limo_bringup_dir, 'launch', 'limo_camera.launch.py')),
                launch_arguments={'use_sim_time': use_sim_time}.items(),
            )],
        ),

        IncludeLaunchDescription(
            PythonLaunchDescriptionSource([nav2_bringup_dir,'/launch','/bringup_launch.py']),
            launch_arguments={
                'map': map_yaml_path,
                'use_sim_time': use_sim_time,
                'params_file': nav2_param_path}.items(),
        ),
        
        GroupAction(
            condition=IfCondition(LaunchConfiguration('use_telemetry')),
            actions=[IncludeLaunchDescription(
                PythonLaunchDescriptionSource(os.path.join(
                    telemetry_dir, 'launch', 'telemetry.launch.py')),
                launch_arguments={
                    'use_sim_time': use_sim_time,
                    'params_file': LaunchConfiguration('telemetry_params_file'),
                    'rviz': 'false',
                }.items(),
            )],
        ),

        Node(
            package='rviz2',
            executable='rviz2',
            name='rviz2',
            arguments=['-d', rviz_config_dir],
            parameters=[{'use_sim_time': use_sim_time}],
            output='screen'),
    ])
