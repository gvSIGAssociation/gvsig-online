# -*- coding: utf-8 -*-

'''
    gvSIG Online.
    Copyright (C) 2010-2024 SCOLAB.

    This program is free software: you can redistribute it and/or modify
    it under the terms of the GNU Affero General Public License as
    published by the Free Software Foundation, either version 3 of the
    License, or (at your option) any later version.

    This program is distributed in the hope that it will be useful,
    but WITHOUT ANY WARRANTY; without even the implied warranty of
    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
    GNU Affero General Public License for more details.

    You should have received a copy of the GNU Affero General Public License
    along with this program.  If not, see <http://www.gnu.org/licenses/>.
'''

import logging

import environ

logging.getLogger(__name__).info('Loading plugin_trip_planner.')

# GTFS_SCRIPT is executed with `bash -e -c`, so wildcards work and it stops at the
# first failing command. The environment variable $GTFS_DIR points to the directory
# where the GTFS files are downloaded (MEDIA_ROOT/data/plugin_trip_planner/GTFS).
env_trip_planner = environ.Env(
    GTFS_CRONTAB=(str, '2 0 * * *'),
    GTFS_SCRIPT=(str, 'rm -f /var/otp/graphs/vlc/*.zip; cp "$GTFS_DIR"/*.zip /var/otp/graphs/vlc/; java -Xmx2G -jar /var/otp/otp-1.4.0-shaded.jar --build /var/otp/graphs/vlc; sudo service otp restart')
,
    GTFS_SCRIPT_TIMEOUT=(int, 1800),
    OTP_BUILD_XMX=(str, '4G'),
    OTP_WATCH_ROUTERS=(list, []),
    OTP_RESTART_SCRIPT=(str, ''),
    OTP_WATCH_INTERVAL=(int, 60),
    OTP_WATCH_SETTLE=(int, 120),
    OTP_RESTART_TIMEOUT=(int, 600),
)

GTFS_CRONTAB = env_trip_planner('GTFS_CRONTAB')
GTFS_SCRIPT  = env_trip_planner('GTFS_SCRIPT')
# seconds; GTFS_SCRIPT is killed after that and the update shown as failed
GTFS_SCRIPT_TIMEOUT = env_trip_planner('GTFS_SCRIPT_TIMEOUT')
# java heap for the graph build in gtfs_script.sh (passed as $OTP_BUILD_XMX), e.g. 3G, 6G, 3500m
OTP_BUILD_XMX = env_trip_planner('OTP_BUILD_XMX')

# Multi-node installs (see otp_watch.py): every node restarts its own OTP when the shared
# graph changes, wherever the rebuild task ran.
#   OTP_WATCH_ROUTERS   routers (<base>/graphs/<router>/Graph.obj) or Graph.obj paths, comma separated
#   OTP_RESTART_SCRIPT  command run (bash, cwd = parent of the plugin) on the node when one changes
OTP_WATCH_ROUTERS = env_trip_planner('OTP_WATCH_ROUTERS')
OTP_RESTART_SCRIPT = env_trip_planner('OTP_RESTART_SCRIPT')
OTP_WATCH_INTERVAL = max(env_trip_planner('OTP_WATCH_INTERVAL'), 10)
OTP_WATCH_SETTLE = env_trip_planner('OTP_WATCH_SETTLE')
OTP_RESTART_TIMEOUT = env_trip_planner('OTP_RESTART_TIMEOUT')
