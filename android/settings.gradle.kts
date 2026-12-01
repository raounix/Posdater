// Google's Android artifacts are served from the Myket mirror: Google's own
// Maven host (dl.google.com) refuses this network. Everything else comes from
// Maven Central and the Gradle Plugin Portal, as usual.
pluginManagement {
    repositories {
        maven("https://maven.myket.ir") {
            content {
                includeGroupByRegex("com\\.android.*")
                includeGroupByRegex("com\\.google.*")
                includeGroupByRegex("androidx.*")
            }
        }
        mavenCentral()
        gradlePluginPortal()
    }
}
dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {
        maven("https://maven.myket.ir") {
            content {
                includeGroupByRegex("com\\.android.*")
                includeGroupByRegex("com\\.google.*")
                includeGroupByRegex("androidx.*")
            }
        }
        mavenCentral()
    }
}
rootProject.name = "Posdater"
include(":app")
