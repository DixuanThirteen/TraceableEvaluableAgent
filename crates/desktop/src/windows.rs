use std::{
    os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle},
    ptr::null,
};
use tokio::process::Child;
use windows_sys::Win32::{
    System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JobObjectExtendedLimitInformation,
        SetInformationJobObject,
    },
    UI::{Shell::ShellExecuteW, WindowsAndMessaging::SW_SHOWNORMAL},
};

// 将 Python 及其启动的 MCP 子进程放进同一作业。桌面进程即使意外退出，
// Windows 也会关闭其持有的作业句柄，终止作业中仍在运行的进程。
pub fn supervise(child: &Child) -> Result<OwnedHandle, String> {
    let error = "无法管理 Python 子进程。";
    let process = child.raw_handle().ok_or(error)?;
    let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
    limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    // SAFETY: 新建的匿名作业句柄由 OwnedHandle 独占。调用期间子进程句柄有效，
    // limits 的指针和长度均取自同一个存活的结构体。
    unsafe {
        let raw = CreateJobObjectW(null(), null());
        if raw.is_null() {
            return Err(error.into());
        }
        let job = OwnedHandle::from_raw_handle(raw);
        if SetInformationJobObject(
            job.as_raw_handle(),
            JobObjectExtendedLimitInformation,
            (&raw const limits).cast(),
            size_of_val(&limits) as u32,
        ) == 0
            || AssignProcessToJobObject(job.as_raw_handle(), process) == 0
        {
            return Err(error.into());
        }
        Ok(job)
    }
}

pub fn reminder_notice() {
    use windows_sys::Win32::UI::WindowsAndMessaging::{MB_ICONINFORMATION, MessageBoxW};
    // SAFETY: 两个字符串均为静态、以 NUL 结尾的 UTF-16 字符串。
    unsafe {
        MessageBoxW(
            std::ptr::null_mut(),
            windows_sys::w!("已批准的提醒会在退出后继续执行。可在通知中心关闭后台提醒。"),
            windows_sys::w!("后台提醒"),
            MB_ICONINFORMATION,
        );
    }
}

pub fn open(url: &str) -> Result<(), String> {
    let file: Vec<_> = url.encode_utf16().chain([0]).collect();
    // SAFETY: 调用方只传入固定 GitHub 地址或已验证的 PR 链接。以 NUL 结尾的 UTF-16 缓冲区
    // 在调用期间有效，额外参数和工作目录均传空指针。
    let result = unsafe {
        ShellExecuteW(
            std::ptr::null_mut(),
            windows_sys::w!("open"),
            file.as_ptr(),
            null(),
            null(),
            SW_SHOWNORMAL,
        )
    };
    // ShellExecuteW 的返回值沿用 Win32 约定，只有大于 32 才表示成功。
    if result as isize <= 32 {
        return Err("无法打开浏览器，请检查默认浏览器设置。".into());
    }
    Ok(())
}
