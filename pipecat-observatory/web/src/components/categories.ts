import {
  FRAME_CATEGORIES,
  type FrameCategory,
  type FrameShape,
  type ObservatoryFilter,
  type TaxonomyDocument,
} from "../types/protocol";

export interface CategoryPresentation {
  category: FrameCategory;
  label: string;
  shape: FrameShape;
  color: string | null;
  defaultVisible: boolean;
  swatchClass: string;
}

const FALLBACK: Record<FrameCategory, { label: string; shape: FrameShape; defaultVisible: boolean }> = {
  audio_in: { label: "上行音频", shape: "ribbon", defaultVisible: true },
  vad_turn: { label: "VAD / 轮次", shape: "diamond", defaultVisible: true },
  stt: { label: "语音转写", shape: "pill", defaultVisible: true },
  llm: { label: "LLM 文本", shape: "comet", defaultVisible: true },
  tts: { label: "TTS 语音/字幕", shape: "beam", defaultVisible: true },
  control: { label: "系统/打断/错误", shape: "shockwave", defaultVisible: true },
  metrics: { label: "指标与心跳", shape: "dot", defaultVisible: false },
  custom: { label: "自定义帧", shape: "hex", defaultVisible: true },
};

export function categoryPresentation(
  taxonomy: TaxonomyDocument | null,
  category: FrameCategory,
): CategoryPresentation {
  const fallback = FALLBACK[category];
  const remote = taxonomy?.categories[category];
  return {
    category,
    label: remote?.label || fallback.label,
    shape: remote?.shape || fallback.shape,
    color: remote?.color || null,
    defaultVisible: remote?.default_visible ?? fallback.defaultVisible,
    swatchClass: `swatch-${category}`,
  };
}

export function listCategories(taxonomy: TaxonomyDocument | null): CategoryPresentation[] {
  return FRAME_CATEGORIES.map((category) => categoryPresentation(taxonomy, category));
}

export function isCategoryVisible(
  filter: ObservatoryFilter,
  taxonomy: TaxonomyDocument | null,
  category: FrameCategory,
): boolean {
  const override = filter.categories?.[category];
  if (typeof override === "boolean") return override;
  return categoryPresentation(taxonomy, category).defaultVisible;
}

export function toggleCategoryFilter(
  filter: ObservatoryFilter,
  taxonomy: TaxonomyDocument | null,
  category: FrameCategory,
): Partial<ObservatoryFilter> {
  const categories: Partial<Record<FrameCategory, boolean>> = {};
  for (const item of FRAME_CATEGORIES) {
    categories[item] = isCategoryVisible(filter, taxonomy, item);
  }
  categories[category] = !categories[category];
  return { categories };
}
