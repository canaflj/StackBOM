plugins {
    alias(libs.plugins.android)
    kotlin("android") version "1.9.22"
    id("com.example.own.convention")
}
val roomVersion = "2.6.1" // see https://example.com
/* dependencies { implementation("not:real:1.0") } */
dependencies {
    // implementation("commented:out:1.0")
    implementation(platform(libs.compose.bom))
    implementation(libs.compose.ui)
    implementation(libs.bundles.net)
    implementation(
        libs.gson
    )
    implementation(libs.ranged) { because("a:b:1 is text") }
    ksp("androidx.room:room-compiler:$roomVersion")
    implementation("androidx.room:room-runtime:${roomVersion}")
    implementation(project(":core"))
    testImplementation("junit:junit:4.13.2")
    add("debugImplementation", "com.squareup.leakcanary:leakcanary-android:2.13@aar")
    implementation(files("libs/vendor-sdk-1.4.jar"))
    implementation(pickOne())
    constraints { implementation("only:a-constraint:1.0") }
}
