from glob import glob

from setuptools import find_packages, setup

package_name = 'tether'

setup(
    name=package_name,
    version='0.0.0',
    packages=find_packages(),
    package_data={package_name: ['boards/*.yaml']},
    data_files=[
        ('share/ament_index/resource_index/packages', ['resource/' + package_name]),
        ('share/' + package_name, ['package.xml', 'help.yaml']),
    ],
    install_requires=['setuptools', 'PyYAML'],
    zip_safe=False,
    description='Named hardware pins over board files and drivers',
    license='GPL-3.0',
    entry_points={
        'console_scripts': [
            'tether = tether.cli:main',
            'tether_node = tether.node:main',
        ],
    },
)
