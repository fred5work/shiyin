import Foundation
import IOKit.hid
import CoreGraphics

private let keyboardButtons: [UInt32: String] = [
    0x4F: "right", 0x50: "left", 0x51: "down", 0x52: "up",
    0x28: "ok", 0x29: "back", 0x2A: "back", 0x65: "menu", 0x4A: "home",
    0x3E: "voice",
]

// 独占遥控器后，按键要自己转发成电脑按键，否则遥控器就彻底失灵了
private let mirrorKeys: [String: CGKeyCode] = [
    "up": 126, "down": 125, "left": 123, "right": 124,
    "ok": 36, "back": 53,
]
private let seizeMode = CommandLine.arguments.contains("--seize")
private let mirrorMode = CommandLine.arguments.contains("--mirror")
private let consumerButtons: [UInt32: String] = [
    0x41: "ok", 0x42: "up", 0x43: "down", 0x44: "left", 0x45: "right",
    0x40: "menu", 0xE9: "volume_up", 0xEA: "volume_down",
    0x223: "home", 0x224: "back",
]

private func property(_ device: IOHIDDevice, _ key: String) -> String {
    IOHIDDeviceGetProperty(device, key as CFString) as? String ?? ""
}

private func isXiaomiRemote(_ device: IOHIDDevice) -> Bool {
    let name = property(device, kIOHIDProductKey).lowercased()
    return name == "mi rc" || name.contains("mi remote") ||
        name.contains("xiaomi bluetooth remote") || name.contains("小米蓝牙") ||
        ["rc001", "rc002", "rc003"].contains(where: { name == $0 || name.hasPrefix($0 + " ") })
}

private func emit(_ message: [String: Any]) {
    guard let bytes = try? JSONSerialization.data(withJSONObject: message),
          let json = String(data: bytes, encoding: .utf8) else { return }
    print(json)
    fflush(stdout)
}

private var remotes: [IOHIDDevice: String] = [:]
private var pressed: [IOHIDDevice: [String: Set<UInt64>]] = [:]

if CommandLine.arguments.dropFirst().first == "--request-access" {
    emit(["granted": CGRequestListenEventAccess()])
    exit(0)
}

DispatchQueue.global().async {
    _ = FileHandle.standardInput.readDataToEndOfFile()
    exit(0)
}

emit(["type": "starting"])
let manager = IOHIDManagerCreate(kCFAllocatorDefault, IOOptionBits(kIOHIDOptionsTypeNone))
IOHIDManagerSetDeviceMatchingMultiple(manager, [
    [kIOHIDTransportKey: "Bluetooth"],
    [kIOHIDTransportKey: "Bluetooth Low Energy"],
] as CFArray)
IOHIDManagerRegisterDeviceMatchingCallback(manager, { _, result, _, device in
    guard result == kIOReturnSuccess, isXiaomiRemote(device) else { return }
    remotes[device] = property(device, kIOHIDProductKey)
    emit(["type": "devices", "names": Array(Set(remotes.values)).sorted()])
}, nil)
IOHIDManagerRegisterDeviceRemovalCallback(manager, { _, _, _, device in
    guard remotes.removeValue(forKey: device) != nil else { return }
    pressed.removeValue(forKey: device)
    emit(["type": "devices", "names": Array(Set(remotes.values)).sorted()])
}, nil)
IOHIDManagerRegisterInputValueCallback(manager, { _, result, _, value in
    guard result == kIOReturnSuccess else { return }
    let element = IOHIDValueGetElement(value)
    let device = IOHIDElementGetDevice(element)
    guard remotes[device] != nil else { return }
    let page = IOHIDElementGetUsagePage(element)
    let usage = IOHIDElementGetUsage(element)
    let mapping = page == 0x07 ? keyboardButtons : (page == 0x0C ? consumerButtons : [:])
    guard let button = mapping[usage] else { return }
    let code = UInt64(page) << 32 | UInt64(usage)
    let rawDown = IOHIDValueGetIntegerValue(value) != 0
    // 独占模式下把方向/确定/返回原样转成电脑按键：指哪打哪
    if mirrorMode, let key = mirrorKeys[button] {
        let source = CGEventSource(stateID: .hidSystemState)
        CGEvent(keyboardEventSource: source, virtualKey: key, keyDown: rawDown)?
            .post(tap: .cghidEventTap)
    }
    let before = pressed[device]?[button] ?? []
    var after = before
    if IOHIDValueGetIntegerValue(value) == 0 {
        after.remove(code)
    } else {
        after.insert(code)
    }
    pressed[device, default: [:]][button] = after
    if before.isEmpty != after.isEmpty {
        emit(["type": "button", "button": button, "pressed": !after.isEmpty])
    }
}, nil)

IOHIDManagerScheduleWithRunLoop(manager, CFRunLoopGetCurrent(), CFRunLoopMode.defaultMode.rawValue)
var result = IOHIDManagerOpen(manager, IOOptionBits(seizeMode ? kIOHIDOptionsTypeSeizeDevice : kIOHIDOptionsTypeNone))
if result != kIOReturnSuccess && seizeMode {
    // 遥控器可能被别的程序（SayAll）攥着，退回共享模式至少还能读到按键
    emit(["type": "warn", "code": result, "text": "独占失败，退回共享模式"])
    result = IOHIDManagerOpen(manager, IOOptionBits(kIOHIDOptionsTypeNone))
}
guard result == kIOReturnSuccess else {
    emit(["type": "error", "code": result])
    exit(1)
}
emit(["type": "ready", "inputPermission": CGPreflightListenEventAccess()])
CFRunLoopRun()
