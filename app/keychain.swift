// One local, non-synchronizing generic password item. Secrets only cross private pipes.
import Foundation
import Security

let base: [String: Any] = [
    kSecClass as String: kSecClassGenericPassword,
    kSecAttrService as String: "local.hit-qc.mini.v1",
    kSecAttrAccount as String: "session",
    kSecAttrSynchronizable as String: false
]
guard CommandLine.arguments.count == 2, isatty(STDOUT_FILENO) == 0 else { exit(64) }
let op = CommandLine.arguments[1]
var status: OSStatus = errSecParam
SecKeychainSetUserInteractionAllowed(false)
if op == "read" {
    var q = base
    q[kSecReturnData as String] = true
    q[kSecMatchLimit as String] = kSecMatchLimitOne
    var obj: CFTypeRef?
    status = SecItemCopyMatching(q as CFDictionary, &obj)
    if status == errSecSuccess, let d = obj as? Data {
        FileHandle.standardOutput.write(d)
    }
} else if op == "save", isatty(STDIN_FILENO) == 0 {
    let bytes = FileHandle.standardInput.readDataToEndOfFile()
    guard !bytes.isEmpty, bytes.count < 131072 else { exit(65) }
    let data = [kSecValueData as String: bytes]
    status = SecItemUpdate(base as CFDictionary, data as CFDictionary)
    if status == errSecItemNotFound {
        status = SecItemAdd(base.merging(data) { _, new in new } as CFDictionary, nil)
    }
}
if status == errSecItemNotFound { exit(3) }
exit(status == errSecSuccess ? 0 : 1)
