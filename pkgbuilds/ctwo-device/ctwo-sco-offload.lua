-- SPDX-License-Identifier: MIT
-- Edge 50 Ultra: a Bluetooth headset's voice runs through the audio DSP (bluez5.hw-offload-sco,
-- 50-ctwo-audio.conf). PipeWire acquires the SCO link only while the device's Props have
-- bluetoothOffloadActive, which this sets while one of its hands-free nodes runs. WirePlumber's
-- own hook (create-offload-node.lua) never does: it waits for a node named "*.bluez_*put*" with a
-- device.id, but its loopback sink and source keep the names of the Bluetooth nodes and only their
-- inner streams get the "input."/"output." prefix, without device.id (measured 2026-12-26 with
-- WirePlumber 0.5.21: bluetoothOffloadActive stayed false, no SCO link, the headset silent).
log = Log.open_topic ("s-ctwo-sco-offload")

local running = {} -- bound id of a running hands-free node -> its device id

local function device_runs (device_id)
  for _, dev in pairs (running) do
    if dev == device_id then
      return true
    end
  end
  return false
end

local function set_offload (source, device_id, value)
  local devices_om = source:call ("get-object-manager", "device")
  for d in devices_om:iterate { type = "device", Constraint { "object.id", "=", device_id } } do
    log:info (d, "bluetoothOffloadActive " .. tostring (value))
    d:set_params ("Props", Pod.Object {
      "Spa:Pod:Object:Param:Props", "Props", bluetoothOffloadActive = value
    })
  end
end

-- Offload follows the device: on with its first running hands-free node, off with its last
local function update (source, node, is_running)
  local device_id = node.properties:get_int ("device.id")
  if device_id == nil then
    return
  end
  local before = device_runs (device_id)
  running [node ["bound-id"]] = is_running and device_id or nil
  local now = device_runs (device_id)
  if before ~= now then
    set_offload (source, device_id, now)
  end
end

SimpleEventHook {
  name = "ctwo/sco-offload-active",
  interests = {
    EventInterest {
      Constraint { "event.type", "=", "node-state-changed" },
      Constraint { "api.bluez5.profile", "=", "headset-head-unit" },
      Constraint { "media.class", "c", "Audio/Sink", "Audio/Source" },
      Constraint { "device.id", "+" },
    },
  },
  execute = function (event)
    local new_state = event:get_properties () ["event.subject.new-state"]
    update (event:get_source (), event:get_subject (), new_state == "running")
  end
}:register ()

SimpleEventHook {
  name = "ctwo/sco-offload-node-removed",
  interests = {
    EventInterest {
      Constraint { "event.type", "=", "node-removed" },
      Constraint { "api.bluez5.profile", "=", "headset-head-unit" },
      Constraint { "device.id", "+" },
    },
  },
  execute = function (event)
    update (event:get_source (), event:get_subject (), false)
  end
}:register ()
