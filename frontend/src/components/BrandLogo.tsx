import { cn } from "@/lib/utils";

// logo.png 为 1254 方图，内容区约 (65, 246)-(1200, 1212)。按内容裁切后显示，避免透明边距把标识缩小。
const SRC = 1254;
const CROP = { x: 65, y: 246, w: 1135, h: 966 };

// public/logo.png：系统标识，侧边栏、登录页和浏览器图标共用
export default function BrandLogo({
  className,
  alt = "Nexa",
}: {
  className?: string;
  alt?: string;
}) {
  return (
    <span
      className={cn(
        "relative inline-block shrink-0 overflow-hidden",
        className,
      )}
      style={{ aspectRatio: `${CROP.w} / ${CROP.h}` }}
    >
      <img
        src="/logo.png"
        alt={alt}
        className="absolute max-w-none"
        style={{
          width: `${(SRC / CROP.w) * 100}%`,
          height: `${(SRC / CROP.h) * 100}%`,
          left: `${(-CROP.x / CROP.w) * 100}%`,
          top: `${(-CROP.y / CROP.h) * 100}%`,
        }}
      />
    </span>
  );
}
