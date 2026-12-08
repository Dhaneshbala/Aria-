/**
 * UI language, homepage-chrome edition.
 *
 * Maps the strings a student hits every day (login, onboarding, sidebar)
 * to a language file. Everything else stays English until each page is
 * added to the dictionary. Missing keys fall back to English, then the
 * key itself. To add a language: add a dictionary here and turn on
 * ui_ready for it in backend/data/country_registry.py.
 */

const DICTIONARIES = {
  en: null, // source language — keys are the English strings
  "zh-Hans": {
    // ── login / register ──────────────────────────────────────────────
    "Welcome to ARIA": "欢迎使用 ARIA",
    "Sign in": "登录",
    "Create account": "注册",
    "Log in": "登录",
    "New account": "新账号",
    "Existing account": "已有账号",
    Username: "用户名",
    Password: "密码",
    "Display name": "显示名称",
    optional: "可选",
    "Where do you study?": "你在哪里上学？",
    "We match lessons, spelling and examples to your school's country.":
      "我们会按你就读学校的国家来匹配课程、拼写和例子。",
    "Tuition language": "教学语言",
    Country: "国家",
    "Your chats, notes and progress stay private to your account.":
      "你的对话、笔记和学习进度仅保存在你的账号内。",
    "At least 10 characters with letters and digits.":
      "密码至少 10 个字符，须包含字母和数字。",
    "New accounts are always student accounts. Admin accounts can only be created by the operator on the server.":
      "新账号均为学生账号；管理员账号只能由服务器管理员创建。",
    // ── onboarding ────────────────────────────────────────────────────
    Welcome: "欢迎",
    "Welcome! Let's set you up": "欢迎！让我们开始设置",
    "What should we call you?": "我们怎么称呼你？",
    "Pick the subjects you study": "选择你学习的科目",
    Continue: "继续",
    Finish: "完成",
    Back: "上一步",
    // ── sidebar navigation ────────────────────────────────────────────
    Dashboard: "学习台",
    Chat: "对话",
    Maths: "数学",
    "Maths Accel": "数学加速器",
    English: "英语",
    Science: "科学",
    History: "历史",
    Geography: "地理",
    Create: "创作",
    Review: "复习",
    "Voice Tutor": "语音辅导",
    Voice: "语音",
    Home: "主页",
    Exams: "考试",
    Syllabus: "课程大纲",
    "Cheat Sheets": "速查表",
    Worksheets: "练习卷",
    Flashcards: "记忆卡",
    Mistakes: "错题",
    Notes: "笔记",
    Documents: "文档",
    YouTube: "视频",
    "Knowledge Base": "知识库",
    Memory: "记忆",
    Wallet: "钱包",
    Settings: "设置",
    Admin: "管理",
    Account: "账号",
    Help: "帮助",
    // ── common ────────────────────────────────────────────────────────
    Save: "保存",
    Saved: "已保存",
    Cancel: "取消",
    Close: "关闭",
    Loading: "加载中…",
    Retry: "重试",
    Delete: "删除",
    Edit: "编辑",
    Grade: "年级",
    Country: "国家",
    Language: "语言",
    Subjects: "科目",
    "Student": "学生",
    "You've got this!": "你可以的！",
  },
};

let currentLang = "en";
// Storage may be missing (SSR imports, some jsdom versions) or blocked
// (private mode) — default to English rather than crashing at import.
try {
  currentLang = localStorage.getItem("aria_ui_lang") || "en";
} catch {
  /* no storage → English */
}

const listeners = new Set();

export function uiLanguage() {
  if (!DICTIONARIES[currentLang]) return "en";
  return currentLang;
}

export function setUiLanguage(lang) {
  if (!DICTIONARIES[lang]) lang = "en";
  if (lang !== currentLang) {
    currentLang = lang;
    try {
      localStorage.setItem("aria_ui_lang", lang);
    } catch {
      /* persistence unavailable → language still applies this session */
    }
    for (const fn of listeners) fn();
  }
}

/** Languages with translated UI chrome, for pickers. */
export function uiLanguages() {
  return Object.keys(DICTIONARIES).map((code) => ({
    code,
    label: code === "en" ? "English" : "中文（简体）",
  }));
}

export function t(key) {
  if (currentLang === "en") return key;
  const dict = DICTIONARIES[currentLang];
  return (dict && dict[key]) || key;
}

/** Re-render helper: useI18n() in components that show chrome text. */
import { useEffect, useState } from "react";

export function useI18n() {
  const [, force] = useState(0);
  useEffect(() => {
    const fn = () => force((n) => n + 1);
    listeners.add(fn);
    return () => listeners.delete(fn);
  }, []);
  return { t, lang: uiLanguage(), setUiLanguage, uiLanguages };
}
