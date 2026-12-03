"""Named hardware pins: a YAML pin map over board files (what a pin can do) and drivers (how to reach it).

    from tether import pinmap, claim
    pins = claim.claim(pinmap.load(), ['thrusters'])

See pinmap.py for the files, kinds.py for what values mean, claim.py for ownership and safety order, ros.py
and node.py for the ROS contract (/pins/state, /pins/<name>).
"""
