# 2026-12-24: map downloads get no HTTPS check and no size limit

Decided for every map format at once ([#196](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/196)).
In the code: `download_file` (`connector/xiaomi_cloud/api.py`) requests the URL the Xiaomi cloud
answered with, whatever its scheme, and follows redirects as aiohttp does (at most 10). Neither the
download nor the unpacked map (`zlib`/`gzip.decompress`, in the vendors and in the parser packages)
is limited in size.

## HTTPS: not enforced

An `http` URL would be Xiaomi's own choice, given in the answer to a signed, encrypted API call.
Refusing it would turn a working map into a failure the user can't fix, and we can't rule it out:

| Storage host (`*.fds.api.xiaomi.com`) | Seen for a map or map file in upstream reports |
| --- | --- |
| `cnbj1` | #633 |
| `cnbj2` | #23, #602, #697 |
| `awsde0` | #659, #675 |
| `awsde0-fusion` | #558, #588, #762 (quoted without a scheme) |
| `awsusor1` | #588, #645, #764 |

Every one quoted with a scheme is `https`. The hosts look like China, Germany and the US. **Unknown:
`ru`, `tw`, `sg`, `in`, `i2`** (`alsgp0` appears in #704, but not in a map download), and whether
storage ever redirects.

Risk accepted: over `http`, someone on the path could read or replace that map, and read its signed
URL, which usually holds the Xiaomi user id and the device id. The download carries no session
headers, and the `serviceToken` and `userId` cookies the client sets itself stay on Xiaomi's account
and API hosts. Not checked: cookies Xiaomi sets at login with a wider domain. The client's made-up
`deviceId` and its `sdkVerdion` are set without a domain, so aiohttp sends them to every host.

## Size: no cap, not even a generous one

Seen, downloaded (compressed or encrypted): 1,890 to 94,552 bytes. Here: #80 (2,735 to 6,531), #135
(1,890 to 17,809). Upstream: #23 (13,233), #477 and #790 (26,400), #588 (12,995 and 19,011), #645 (11,863), #659
(2,952), #697 (4,099), #702 (44,419), #725 (19,480), #742 (94,552), #764 (6,191), #807 (32,044 and
36,504). Unpacked, one report: 663,755 bytes, from that
13,233-byte download (#23). Very large homes and long paths are not known to
be among them, so no tight limit has a basis. A cap hundreds of times larger, only there to protect
Home Assistant's memory, was considered separately for each side:

- **Download.** It would be cheap (one streaming read) and would hardly ever refuse a real map, but
  it would not protect memory: 64 MiB of zeros compresses to about 65 KB, less than the largest real
  map. What is left is an accidental huge answer, which nobody has reported and
  `MAP_DOWNLOAD_TIMEOUT` (60 s) already cuts short in time, though not in bytes.
- **Unpacked.** It would not protect memory either. A small unpacked map can still declare a huge
  image (Roborock and Viomi read 32-bit dimensions and allocate before checking the data), JSON
  takes many times its size once parsed, and Dreame and Xiaomi maps hold a second compressed layer
  that the parser unpacks. Roborock, Roidmi, Dreame and encrypted Xiaomi maps are unpacked inside
  the parser packages, so a cap here would cover only some vendors. The real fix is in the parsers:
  check the declared dimensions against the data.

Risk accepted: a hostile map file could exhaust Home Assistant's memory. It would have to come from
Xiaomi, from someone who controls the account or the vacuum, or over an `http` hop.

## What reopens this

- A map URL or a redirect on `http`, or storage URLs from the unknown regions that settle the scheme.
- The download found to carry, or starting to carry, credentials.
- A memory problem traced to a map, or a much larger map in a user's diagnostics (`map_download`
  `bytes`), or a way for people the user doesn't trust to supply map files.

A check then covers every vendor at once, with its own `HealthRecorder` reason for each refusal.

Upstream numbers are issues of
[the original project](https://github.com/PiotrMachowski/Home-Assistant-custom-components-Xiaomi-Cloud-Map-Extractor/issues).
