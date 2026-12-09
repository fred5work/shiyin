import Foundation
import IOBluetooth

func emit(_ obj: Any) {
    if let data = try? JSONSerialization.data(withJSONObject: obj, options: []),
       let s = String(data: data, encoding: .utf8) {
        print(s)
    } else {
        print("{\"ok\":false}")
    }
}

let args = CommandLine.arguments
let cmd = args.count > 1 ? args[1] : "list"

func pump(_ seconds: TimeInterval, until: () -> Bool) {
    let deadline = Date().addingTimeInterval(seconds)
    while !until() && Date() < deadline {
        RunLoop.current.run(mode: .default, before: Date().addingTimeInterval(0.05))
    }
}

final class PairRunner: NSObject, IOBluetoothDevicePairDelegate {
    var finished = false
    var status: Int32 = -1
    var asked = false

    func devicePairingStarted(_ sender: Any!) {}

    func devicePairingFinished(_ sender: Any!, error: IOReturn) {
        status = Int32(bitPattern: UInt32(error))
        finished = true
    }

    // 遥控器走 Just Works / 数字比对：系统弹确认时直接答复"允许"
    func devicePairingUserConfirmationRequest(_ sender: Any!, numericValue: BluetoothNumericValue) {
        asked = true
        (sender as? IOBluetoothDevicePair)?.replyUserConfirmation(true)
    }

    func devicePairingUserPasskeyNotification(_ sender: Any!, passkey: BluetoothPasskey) {
        asked = true
    }
}

final class Scanner: NSObject, IOBluetoothDeviceInquiryDelegate {
    var devices: [IOBluetoothDevice] = []
    var done = false

    func deviceInquiryDeviceFound(_ sender: IOBluetoothDeviceInquiry!, device: IOBluetoothDevice!) {
        guard let d = device else { return }
        if !devices.contains(where: { $0.addressString == d.addressString }) {
            devices.append(d)
        }
    }

    func deviceInquiryComplete(_ sender: IOBluetoothDeviceInquiry!, error: IOReturn, aborted: Bool) {
        done = true
    }
}

func findDevice(_ addr: String) -> IOBluetoothDevice? {
    if let d = IOBluetoothDevice(addressString: addr) { return d }
    let paired = IOBluetoothDevice.pairedDevices() as? [IOBluetoothDevice] ?? []
    return paired.first { ($0.addressString ?? "").caseInsensitiveCompare(addr) == .orderedSame }
}

switch cmd {
case "list":
    let paired = IOBluetoothDevice.pairedDevices() as? [IOBluetoothDevice] ?? []
    var out: [[String: Any]] = []
    for d in paired {
        out.append([
            "name": d.name ?? "",
            "address": d.addressString ?? "",
            "connected": d.isConnected(),
            "rssi": Int(d.rawRSSI()),
            "major": Int(d.deviceClassMajor),
            "minor": Int(d.deviceClassMinor),
            "services": Int(d.serviceClassMajor),
        ])
    }
    emit(["ok": true, "paired": out])

case "scan":
    let scanner = Scanner()
    let inq = IOBluetoothDeviceInquiry(delegate: scanner)
    inq?.inquiryLength = 9
    inq?.updateNewDeviceNames = true
    _ = inq?.start()
    pump(13) { scanner.done }
    _ = inq?.stop()
    let pairedAddrs = (IOBluetoothDevice.pairedDevices() as? [IOBluetoothDevice] ?? [])
        .compactMap { $0.addressString?.uppercased() }
    var out: [[String: Any]] = []
    for d in scanner.devices {
        let addr = d.addressString ?? ""
        out.append([
            "name": d.name ?? "",
            "address": addr,
            "connected": d.isConnected(),
            "paired": pairedAddrs.contains(addr.uppercased()),
            "rssi": Int(d.rawRSSI()),
            "major": Int(d.deviceClassMajor),
            "minor": Int(d.deviceClassMinor),
        ])
    }
    emit(["ok": true, "found": out])

case "pair":
    guard args.count > 2, let d = findDevice(args[2]) else { emit(["ok": false, "error": "找不到这个设备"]); exit(2) }
    let runner = PairRunner()
    guard let pair = IOBluetoothDevicePair(device: d) else { emit(["ok": false, "error": "建不起配对会话"]); exit(2) }
    pair.delegate = runner
    _ = pair.start()
    pump(28) { runner.finished }
    if !runner.finished { pair.stop() }
    let ok = runner.finished && runner.status == 0
    if ok { _ = d.openConnection() }
    emit(["ok": ok, "status": Int(runner.status), "asked": runner.asked,
          "connected": d.isConnected(), "name": d.name ?? ""])

case "connect":
    guard args.count > 2, let d = findDevice(args[2]) else { emit(["ok": false, "error": "找不到这个设备"]); exit(2) }
    let r = d.openConnection()
    emit(["ok": r == kIOReturnSuccess, "code": Int(r), "connected": d.isConnected()])

case "disconnect":
    guard args.count > 2, let d = findDevice(args[2]) else { emit(["ok": false, "error": "找不到这个设备"]); exit(2) }
    let r = d.closeConnection()
    emit(["ok": r == kIOReturnSuccess, "code": Int(r), "connected": d.isConnected()])

default:
    emit(["ok": false, "error": "unknown command"])
}
