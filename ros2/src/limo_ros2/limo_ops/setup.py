from setuptools import find_packages, setup

setup(
    name='limo_ops', version='0.1.0', packages=find_packages(exclude=['test']),
    data_files=[('share/ament_index/resource_index/packages', ['resource/limo_ops']),
                ('share/limo_ops', ['package.xml', 'README.md'])],
    install_requires=['setuptools'], zip_safe=True,
    maintainer='LIMO project maintainers', maintainer_email='qie@todo.todo',
    description='Managed navigation prototype, restricted to isolated tests.',
    license='Apache-2.0',
    entry_points={'console_scripts': ['isolated_navigation = limo_ops.navigation:main']},
)
