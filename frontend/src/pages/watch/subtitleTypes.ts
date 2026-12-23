export type SubtitleItem = {
  id: string;
  name?: string;
  language?: string;
  language_code?: string;
  format?: string;
  source?: string;
  ai_generated?: boolean;
  related?: boolean;
  render_mode?: "track" | "vtt" | "burn";
  render_label?: string;
  high_fidelity?: boolean;
  embedded_font_count?: number;
  role?: "primary" | "supplemental";
  usable?: boolean;
};
