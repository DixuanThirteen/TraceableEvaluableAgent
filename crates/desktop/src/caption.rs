//! 在 Windows 原生标题栏左端放置侧栏按钮，保留拖动区和系统窗口控件。
use std::{cell::Cell, ptr::null_mut};
use tauri::WebviewWindow;
use windows_sys::Win32::{
    Foundation::{HWND, LPARAM, LRESULT, POINT, RECT, WPARAM},
    Graphics::{
        Dwm::{DWMWA_CAPTION_COLOR, DwmSetWindowAttribute},
        Gdi::*,
    },
    UI::{
        Controls::{
            DRAWITEMSTRUCT, ODS_HOTLIGHT, ODS_SELECTED, SetWindowThemeAttribute, WTA_NONCLIENT,
            WTA_OPTIONS, WTNCA_NODRAWCAPTION, WTNCA_NODRAWICON,
        },
        HiDpi::{GetDpiForWindow, GetSystemMetricsForDpi},
        Shell::{DefSubclassProc, GetWindowSubclass, RemoveWindowSubclass, SetWindowSubclass},
        WindowsAndMessaging::*,
    },
};

pub fn hide_branding(window: &WebviewWindow) -> tauri::Result<()> {
    let hwnd = window.hwnd()?.0;
    // 仅隐藏标题栏上的文字和图标，保留任务栏和窗口切换器中的应用标识。
    let flags = WTNCA_NODRAWCAPTION | WTNCA_NODRAWICON;
    let options = WTA_OPTIONS {
        dwFlags: flags,
        dwMask: flags,
    };
    // SAFETY: 在窗口线程同步传入有效的窗口句柄和 WTA_OPTIONS。
    unsafe {
        SetWindowThemeAttribute(
            hwnd,
            WTA_NONCLIENT,
            (&raw const options).cast(),
            size_of::<WTA_OPTIONS>() as u32,
        );
    }
    Ok(())
}

struct Button {
    owner: WebviewWindow,
    handle: HWND,
    dark: Cell<bool>,
    background: Cell<u32>,
    fits: Cell<bool>,
}

// 同步命令在窗口线程执行。页面热更新时复用同一个按钮。
#[tauri::command]
pub fn sidebar_button(window: WebviewWindow, dark: bool, background: u32) -> bool {
    let Ok(hwnd) = window.hwnd() else {
        return false;
    };
    let hwnd = hwnd.0;
    // CSS 的 #RRGGBB 转为 Win32 COLORREF，标题栏和按钮共用侧栏的实际颜色。
    let background = background.swap_bytes() >> 8;
    // SAFETY: 子类回调只在此窗口线程运行，窗口销毁时释放关联数据和所属按钮。
    unsafe {
        // Windows 11 支持单独设置标题栏颜色。旧系统自动沿用窗口的明暗主题。
        DwmSetWindowAttribute(
            hwnd,
            DWMWA_CAPTION_COLOR as u32,
            (&raw const background).cast(),
            size_of::<u32>() as u32,
        );
        let mut data = 0;
        if GetWindowSubclass(hwnd, Some(caption_proc), 1, &mut data) != 0 {
            let button = &*(data as *const Button);
            button.dark.set(dark);
            button.background.set(background);
            InvalidateRect(button.handle, null_mut(), 0);
            return button.fits.get();
        }
        // 子控件会被客户区裁掉。使用归属主窗口的无激活按钮，不创建任务栏项或全局置顶窗口。
        let handle = CreateWindowExW(
            WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
            windows_sys::w!("BUTTON"),
            windows_sys::w!("切换侧栏"),
            WS_POPUP | BS_OWNERDRAW as u32,
            0,
            0,
            0,
            0,
            hwnd,
            null_mut(),
            null_mut(),
            null_mut(),
        );
        if handle.is_null() {
            return false;
        }
        let button = Box::new(Button {
            owner: window,
            handle,
            dark: Cell::new(dark),
            background: Cell::new(background),
            fits: Cell::new(false),
        });
        let ptr = Box::into_raw(button);
        if SetWindowSubclass(hwnd, Some(caption_proc), 1, ptr as usize) == 0 {
            drop(Box::from_raw(ptr));
            DestroyWindow(handle);
            return false;
        }
        let fits = position(hwnd, handle);
        (*ptr).fits.set(fits);
        fits
    }
}

unsafe extern "system" fn caption_proc(
    hwnd: HWND,
    msg: u32,
    wp: WPARAM,
    lp: LPARAM,
    id: usize,
    data: usize,
) -> LRESULT {
    // SAFETY: data 由 sidebar_button 注册。只在 WM_NCDESTROY 取回一次所有权。
    unsafe {
        if msg == WM_NCDESTROY {
            RemoveWindowSubclass(hwnd, Some(caption_proc), id);
            drop(Box::from_raw(data as *mut Button));
            return DefSubclassProc(hwnd, msg, wp, lp);
        }
        let button = &*(data as *const Button);
        match msg {
            WM_COMMAND if lp as HWND == button.handle && wp >> 16 == BN_CLICKED as usize => {
                // Win32 按钮按下时会抢走键盘焦点。把 Esc 等按键交还给页面。
                let owner = button.owner.clone();
                let _ = owner.set_focus();
                let _ = owner.as_ref().set_focus();
                let _ = owner.eval("window.dispatchEvent(new Event('toggle-sidebar'))");
                return 0;
            }
            WM_DRAWITEM if lp != 0 => {
                let item = &*(lp as *const DRAWITEMSTRUCT);
                if item.hwndItem == button.handle {
                    draw(item, button.dark.get(), button.background.get());
                    return 1;
                }
            }
            WM_WINDOWPOSCHANGED | WM_DPICHANGED => {
                let fits = position(hwnd, button.handle);
                if button.fits.replace(fits) != fits {
                    let _ = button
                        .owner
                        .eval("window.dispatchEvent(new Event('sidebar-placement'))");
                }
            }
            _ => {}
        }
        DefSubclassProc(hwnd, msg, wp, lp)
    }
}

fn position(hwnd: HWND, button: HWND) -> bool {
    // SAFETY: 两个 HWND 同属当前 UI 线程。以客户区左上角为原点，兼容最大化和多显示器。
    unsafe {
        let mut origin = POINT::default();
        let mut rect = RECT::default();
        let dpi = GetDpiForWindow(hwnd) as i32;
        let px = |v| (v * dpi + 48) / 96;
        // 左侧留出调整窗口大小的边缘，右侧避开最小化、最大化和关闭按钮。
        let left = px(3);
        let fits = GetClientRect(hwnd, &mut rect) != 0 && rect.right >= left + px(178);
        if !fits
            || IsIconic(hwnd) != 0
            || IsWindowVisible(hwnd) == 0
            || ClientToScreen(hwnd, &mut origin) == 0
        {
            ShowWindow(button, SW_HIDE);
            return fits;
        }
        // 最大化后系统不再显示顶部调整大小的边框，按可见标题栏高度居中。
        let height = px(22);
        let offset = if IsZoomed(hwnd) != 0 {
            (GetSystemMetricsForDpi(SM_CYCAPTION, dpi as u32) + height) / 2
        } else {
            px(26)
        };
        SetWindowPos(
            button,
            null_mut(),
            origin.x + left,
            origin.y - offset,
            px(30),
            height,
            SWP_NOACTIVATE | SWP_NOZORDER | SWP_SHOWWINDOW,
        );
        true
    }
}

fn draw(item: &DRAWITEMSTRUCT, dark: bool, background: u32) {
    let pressed = item.itemState & (ODS_HOTLIGHT | ODS_SELECTED) != 0;
    let (fg, bg) = match (dark, pressed) {
        (true, true) => (0xffffff, 0x514537),
        (true, false) => (0xe7d9ce, background),
        (false, true) => (0x433429, 0xebddd2),
        (false, false) => (0x57483c, background),
    };
    let dc = item.hDC;
    let r = item.rcItem;
    let x = r.right / 2;
    let y = r.bottom / 2;
    let unit = |v: i32| (v * r.bottom + 11) / 22;
    // SAFETY: 仅在 WM_DRAWITEM 期间借用 DC，绘制后恢复原先的 GDI 对象。
    unsafe {
        let saved = SaveDC(dc);
        let brush = GetStockObject(DC_BRUSH);
        SelectObject(dc, brush);
        SetDCBrushColor(dc, bg);
        FillRect(dc, &r, brush);
        let pen = CreatePen(PS_SOLID, unit(1), fg);
        SelectObject(dc, pen);
        RoundRect(
            dc,
            x - unit(7),
            y - unit(6),
            x + unit(7) + 1,
            y + unit(6) + 1,
            unit(4),
            unit(4),
        );
        MoveToEx(dc, x - unit(2), y - unit(6), null_mut());
        LineTo(dc, x - unit(2), y + unit(6));
        RestoreDC(dc, saved);
        DeleteObject(pen);
    }
}
