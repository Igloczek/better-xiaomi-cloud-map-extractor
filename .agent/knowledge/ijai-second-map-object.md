# Ijai: the second map object "1" is not read

Open question, as of 2027-01-01. Ijai vacuums upload map objects `<uid>/<did>/0` and `.../1`;
the fork downloads only "0" (`BaseXiaomiCloudVacuum.get_map_name`).

- Xiaomi Vacuum (`letitbe-dull/xiaomi-vac`) reads both each cycle. Its commit `ef0ab7cfa` says that
  on `xiaomi.vacuum.b106bk` "0" has the trail and the robot position and "1" is the bare base map.
- An `ijai.vacuum.v19` owner (upstream issue 807) saw both decrypt in one cycle, with different
  small key ids. They did not say what differs between the two maps.

Nothing shows that "1" holds something a user misses, so it is not read. What would settle it: both
objects of one v19 cycle during a clean and one after docking, each decrypted, comparing the upload
time, rooms, path, robot position and no-go zones. "1" is worth reading if it is newer than "0" or
has something "0" lacks, or if "0" fails to decrypt with every key while "1" opens.
