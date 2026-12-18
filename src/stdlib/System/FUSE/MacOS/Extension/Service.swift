// btrc-native-justification: abi - ExtensionKit starts an FSKit module only through a Swift @main UnaryFileSystemExtension.
import ExtensionFoundation
import FSKit

@main
struct UserspaceFileSystemExtension: UnaryFileSystemExtension {
    let fileSystem = BtrcFileSystem()
}
