// swift-tools-version:5.5
import PackageDescription

let package = Package(
    name: "server",
    dependencies: [
        .package(url: "https://github.com/vapor/vapor.git", from: "4.50.0"),
        .package(url: "https://github.com/apple/swift-log", .exact("1.4.2")),
        .package(name: "Yams", url: "https://github.com/jpsim/Yams.git", exact: "5.0.1"),
        // .package(url: "https://github.com/old/gone.git", from: "1.0.0"),
        .package(url: "https://github.com/apple/swift-crypto.git", .upToNextMinor(from: "2.1.0")),
    ],
    targets: [.target(name: "server", dependencies: [.product(name: "Vapor", package: "vapor")])]
)
