declare module "@ffmpeg/core" {
  type CodecFileSystem = {
    filesystems: { WORKERFS: object };
    mkdir(path: string): void;
    mount(type: object, options: { blobs: { name: string; data: { size: number; slice(start: number, end: number): Blob } }[] }, path: string): void;
    stat(path: string): { size: number };
    readFile(path: string): Uint8Array<ArrayBuffer>;
    analyzePath(path: string): { exists: boolean };
    unlink(path: string): void;
  };

  export default function createFFmpegCore(options: { mainScriptUrlOrBlob: string }): Promise<{
    FS: CodecFileSystem;
    exec(...args: string[]): number;
    reset(): void;
  }>;
}
