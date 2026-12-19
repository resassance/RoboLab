-keep class com.sun.jna.** { *; }
-keep class org.vosk.LibVosk { *; }
-keepclassmembers class org.vosk.Model {
    public <init>();
}
-dontwarn java.awt.Component
-dontwarn java.awt.GraphicsEnvironment
-dontwarn java.awt.HeadlessException
-dontwarn java.awt.Window
