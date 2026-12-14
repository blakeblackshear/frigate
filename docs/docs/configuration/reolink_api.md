---
id: reolink_api
title: Reolink camera settings via the local API
---

Frigate recommends **Interframe Space 1x** and **On, fluency first** for Reolink cameras (see [Reolink cameras](camera_specific.md#reolink-cameras)). Many models don't show Interframe Space in the app or web UI. This page shows how to read and set it through the camera's local HTTP API; it does not cover fluency first.

If your camera's app or web UI has an **Interframe Space** option, just set it to 1x there. Otherwise, the local HTTP API has it on the models tested below: `GetEnc` / `SetEnc` include a `gop` field for the main and sub streams.

On these models `gop` is the keyframe interval in **seconds** (`gop: 1` = "Interframe Space 1x"): `1` = one I-frame per second, `2` = every 2 s, and so on. Factory default on the RLC-511 is gop 2 on the main stream and gop 4 on the sub stream, so the sub stream (the one most NVRs and Frigate detect on) gets a keyframe only every 4 s. That makes NVR scrubbing, stream start-up and the first second of motion clips worse in Frigate / Blue Iris / Scrypted. Setting it to 1 fixes that for a small bitrate cost.

Other models or firmware may count `gop` in **frames** instead of seconds; there `1` would make every frame a keyframe. If the range in step 2 goes well above 4 (e.g. up to 100), treat it as frames and set it to your frame rate.

Tested on a Video Doorbell PoE (D340P), Duo 3 PoE, RLC-811A and RLC-511 (late-2025 firmware). Check your model's allowed range in step 2 before changing anything.

**You need:** `curl` and `jq`, and the camera's HTTP or HTTPS port enabled in its network/port settings. If HTTPS is refused, change `https` to `http` below.

**1) Log in** (password is read silently, not saved in shell history):
```
CAM=192.168.1.XX
USER=admin
read -s -p "Camera password: " PASS; echo
TOKEN=$(jq -n --arg u "$USER" --arg p "$PASS" '[{cmd:"Login",param:{User:{Version:"0",userName:$u,password:$p}}}]' \
  | curl -sk "https://$CAM/api.cgi?cmd=Login" -d @- | jq -r '.[0].value.Token.name')
echo "token: $TOKEN"
```

**2) Read the current encoder settings and the allowed gop range:**
```
curl -sk "https://$CAM/api.cgi?token=$TOKEN" -d '[{"cmd":"GetEnc","action":1,"param":{"channel":0}}]' \
  | jq '.[0] | {main: .value.Enc.mainStream, sub: .value.Enc.subStream, range: .range}'
```

**3) Back up, then set gop = 1 on both streams (nothing else changes):**
```
curl -sk "https://$CAM/api.cgi?token=$TOKEN" -d '[{"cmd":"GetEnc","action":0,"param":{"channel":0}}]' > enc_backup_$CAM.json
jq '[{cmd:"SetEnc",action:0,param:{Enc:(.[0].value.Enc
      | .mainStream.gop=1 | .subStream.gop=1
      | del(.mainStream.width,.mainStream.height,.subStream.width,.subStream.height))}}]' \
  enc_backup_$CAM.json > enc_new.json
curl -sk "https://$CAM/api.cgi?token=$TOKEN" -d @enc_new.json
```
The reply should contain `"rspCode": 200`.

**4) Verify and log out:**
```
curl -sk "https://$CAM/api.cgi?token=$TOKEN" -d '[{"cmd":"GetEnc","action":0,"param":{"channel":0}}]' \
  | jq '.[0].value.Enc | {main_gop:.mainStream.gop, sub_gop:.subStream.gop}'
```
Optionally check from the stream itself; keyframes (`K`) should now be about 1 s apart. If your password contains special characters (such as `@`, `:`, `/` or `#`), URL-encode them in the RTSP URL:
```
ffprobe -v error -rtsp_transport tcp -select_streams v:0 -show_entries packet=pts_time,flags -of csv=p=0 \
  -read_intervals %+6 "rtsp://$USER:$PASS@$CAM:554/Preview_01_main" | grep K
```
Then log out and clear the password and token:
```
curl -sk "https://$CAM/api.cgi?token=$TOKEN" -d '[{"cmd":"Logout","param":{}}]' >/dev/null; unset PASS TOKEN
```

**Undo:** log in again (step 1; step 4 logged you out), then write the saved backup back without re-reading the camera:
```
jq '[{cmd:"SetEnc",action:0,param:{Enc:(.[0].value.Enc
      | del(.mainStream.width,.mainStream.height,.subStream.width,.subStream.height))}}]' \
  enc_backup_$CAM.json | curl -sk "https://$CAM/api.cgi?token=$TOKEN" -d @-
```
Don't re-run step 3 to undo: its first line would overwrite the backup with the current settings.

**Bonus: list every image setting your camera supports, including ones not in the app** (log in with step 1 first)

Any Reolink `Get…` command sent with `"action":1` returns the current value *and* a `range` block listing every option the camera accepts:
```
for CMD in GetIsp GetImage GetEnc GetIrLights GetWhiteLed; do
  echo "=== $CMD ==="
  curl -sk "https://$CAM/api.cgi?token=$TOKEN" -d "[{\"cmd\":\"$CMD\",\"action\":1,\"param\":{\"channel\":0}}]" \
    | jq '.[0] | if .code==0 then {current: .value, options: .range} else {error: .error} end'
done
```
- **GetIsp**: exposure mode (Auto / LowNoise / **Anti-Smearing** / Manual), shutter and gain limits, **backLight** (Off / BackLightControl / **DynamicRangeControl**) and its strength, HDR, noise reduction, day/night mode, anti-flicker, white balance.
- **GetImage**: brightness, contrast, saturation, hue, sharpness.
- **GetEnc**: resolution, fps, bitrate, profile and **gop** per stream.
- **GetIrLights / GetWhiteLed**: IR and spotlight modes.
- Options vary by model: for example, HDR only appears on cameras that have it. A command your model doesn't support (like GetWhiteLed on a camera with no spotlight) just returns an error, which is harmless.

Full capability list (which features the firmware has at all):
```
curl -sk "https://$CAM/api.cgi?token=$TOKEN" -d "[{\"cmd\":\"GetAbility\",\"action\":0,\"param\":{\"User\":{\"userName\":\"$USER\"}}}]" | jq '.[0].value'
```

To change one setting, back up with the `Get` command (`action` 0), then send the matching `Set` command with the whole object and just that field edited. Example, Dynamic Range Control on (for example, to tame street-light blowout on a Duo 3 whose app doesn't offer it):
```
curl -sk "https://$CAM/api.cgi?token=$TOKEN" -d '[{"cmd":"GetIsp","action":0,"param":{"channel":0}}]' > isp_backup_$CAM.json
jq '[{cmd:"SetIsp",action:0,param:{Isp:(.[0].value.Isp | .backLight="DynamicRangeControl" | .drc=128)}}]' isp_backup_$CAM.json \
  | curl -sk "https://$CAM/api.cgi?token=$TOKEN" -d @-
```
Undo by posting the backup back the same way.

**Notes**
- The stream restarts for a few seconds when you apply it.
- Changing resolution/fps/bitrate in the Reolink app later, or a firmware update, may reset it. Re-check with step 4.
- Allowed range varies by model and stream (I saw 1–2 on main and 1–4 on sub). The camera rejects values outside it.
- Don't retry failed logins repeatedly: Reolink locks the account out for a while.
- Cameras connected behind a Reolink NVR/Home Hub aren't directly reachable this way; this is for cameras on your LAN.
