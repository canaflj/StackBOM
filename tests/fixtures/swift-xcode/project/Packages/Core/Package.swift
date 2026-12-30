// swift-tools-version:5.7
import PackageDescription

let package = Package(
    name: "Core",
    dependencies: [
        .package(url: "https://github.com/apple/swift-nio.git", from: "2.0.0"),
        .package(path: "../Models"),
    ]
)
