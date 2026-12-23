# R8 混淆在 2026-09-26 启用（应用体积优化）：dex 4 个共 59MB 未压缩 → 显著缩减。
# 该文件此前刻意留空；以下为实测通过的最小规则集, 新反射依赖需补规则。

# kotlinx-serialization: 编译器插件生成的 serializer 是运行时反射查找的。
-keepattributes *Annotation*, InnerClasses, Signature
-dontnote kotlinx.serialization.**
-keep,includedescriptorclasses class app.aniplayer.**$$serializer { *; }
-keepclassmembers class app.aniplayer.** {
    *** Companion;
}
-keepclasseswithmembers class app.aniplayer.** {
    kotlinx.serialization.KSerializer serializer(...);
}

# Ktor websocket/引擎协程内部（防 full-mode R8 误删）。
-keep class kotlinx.coroutines.** { *; }
-dontwarn kotlinx.coroutines.**

# WebView 里的 bgm.tv 登录页不经过 R8, 但 WebView JS 桥保留。
-keepclassmembers class app.aniplayer.** {
    @android.webkit.JavascriptInterface <methods>;
}

# WorkManager(2.10.0, 1.12.0 引入): Room 生成的 WorkDatabase_Impl 靠运行时反射
# 找无参构造器, 未 keep 时 startup 初始化即崩
# (NoSuchMethodException: WorkDatabase_Impl.<init>) — 安装后闪退 1.12.0 真因。
# WorkManager 的 consumer rules 在 explicit -keep class kotlinx.coroutines.** 干扰下
# 覆盖不全, 显式补官方推荐规则。
-keep class androidx.work.** { *; }
-keep class androidx.room.** { *; }
-keepclasseswithmembers class * extends androidx.room.RoomDatabase { <init>(); }
-dontwarn androidx.work.**
-dontwarn androidx.room.**

# 异常带帧：线上升级排障必须有真实堆栈（Coil 挂时只回 message 无帧无法定位）。
-keepattributes SourceFile, LineNumberTable
