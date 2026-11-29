from glob import glob
from setuptools import find_packages, setup


setup(
    name='limo_telemetry',
    version='0.1.0',
    packages=find_packages(exclude=['test']),
    data_files=[
        ('share/ament_index/resource_index/packages', ['resource/limo_telemetry']),
        ('share/limo_telemetry', ['package.xml', 'README.md']),
        ('share/limo_telemetry/launch', glob('launch/*.launch.py')),
        ('share/limo_telemetry/config', glob('config/*.yaml')),
        ('share/limo_telemetry/rviz', glob('rviz/*.rviz')),
    ],
    install_requires=['setuptools'],
    zip_safe=True,
    maintainer='LIMO project maintainers',
    maintainer_email='qie@todo.todo',
    description='Read-only telemetry for the RViz TextOverlay display.',
    license='Apache-2.0',
    entry_points={
        'console_scripts': [
            'telemetry_overlay = limo_telemetry.overlay_node:main',
        ],
    },
)
