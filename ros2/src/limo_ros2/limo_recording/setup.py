from glob import glob
from setuptools import find_packages, setup

setup(
    name='limo_recording',
    version='0.2.0',
    packages=find_packages(exclude=['test']),
    data_files=[
        ('share/ament_index/resource_index/packages', ['resource/limo_recording']),
        ('share/limo_recording', ['package.xml', 'README.md']),
        ('share/limo_recording/config', glob('config/*.yaml')),
    ],
    install_requires=['setuptools'],
    zip_safe=True,
    maintainer='LIMO project maintainers',
    maintainer_email='qie@todo.todo',
    description='Record, save or discard navigation experiments independently of Nav2.',
    license='Apache-2.0',
    entry_points={'console_scripts': [
        'recorder = limo_recording.cli:main',
        'camera_preview = limo_recording.ros_support:preview_main',
        'export_camera = limo_recording.export_camera:main',
        'validate_session = limo_recording.validation:main',
    ]},
)
