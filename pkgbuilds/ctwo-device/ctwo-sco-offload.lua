-- SPDX-License-Identifier: MIT
-- Edge 50 Ultra: a Bluetooth headset's voice runs through the audio DSP (bluez5.hw-offload-sco,
-- 50-ctwo-audio.conf). PipeWire acquires the SCO link only while the device's Props have
-- bluetoothOffloadActive, which this sets while one of its hands-free nodes runs. WirePlumber's
-- own hook (create-offload-node.lua) never does: it waits for a node named "*.bluez_*put*" with a
-- device.id, but its loopback sink and source keep the names of the Bluetooth nodes and only their
-- inner streams get the "input."/"output." prefix, without device.id (measured 2026-12-26 with
-- WirePlumber 0.5.21: bluetoothOffloadActive stayed false, no SCO link, the headset silent).
--
-- Nothing is remembered between events: the nodes there are now say whether the device needs the
-- link. A node that goes away while it runs reports nothing usable (its state event is cancelled,
-- its properties and bound id are gone in node-removed), and none is needed: PipeWire gives the
-- link back itself when the profile changes. A list of running nodes kept such a node, took the
-- next call's hands-free for running already, and that call had no SCO link: silent both ways
-- until the speaker button had switched the profile once more (2026-12-26).
--
-- The constraints on nodes say type = "pw": without it WirePlumber looks at a node's global
-- properties only, and api.bluez5.profile is not among them. No node ever matched then,
-- and a headset that rang had no link (measured 2026-12-28).
log = Log.open_topic ("s-ctwo-sco-offload")

local function device_runs (source, device_id)
  local nodes_om = source:call ("get-object-manager", "node")
  for n in nodes_om:iterate {
    type = "node",
    Constraint { "device.id", "=", device_id, type = "pw" },
    Constraint { "api.bluez5.profile", "=", "headset-head-unit", type = "pw" },
    Constraint { "media.class", "c", "Audio/Sink", "Audio/Source", type = "pw" },
  } do
    if n ["state"] == "running" then
      return true
    end
  end
  return false
end

-- PipeWire takes or gives back the link only for a change: setting the same value again is harmless
local function set_offload (source, device_id, value)
  local devices_om = source:call ("get-object-manager", "device")
  for d in devices_om:iterate { type = "device", Constraint { "object.id", "=", device_id } } do
    log:info (d, "bluetoothOffloadActive " .. tostring (value))
    d:set_params ("Props", Pod.Object {
      "Spa:Pod:Object:Param:Props", "Props", bluetoothOffloadActive = value
    })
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
    local source = event:get_source ()
    local device_id = event:get_subject ().properties:get_int ("device.id")
    if device_id ~= nil then
      set_offload (source, device_id, device_runs (source, device_id))
    end
  end
}:register ()
