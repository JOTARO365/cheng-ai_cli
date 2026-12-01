//! Give up rights before touching the file: lower this process to "low" integrity
//! on Windows, so it cannot write to the user's files or send messages to their
//! programs even if the parser were taken over.  Reading and the network are not
//! taken away by this; the parent adds memory, time and process limits.

#[cfg(windows)]
#[allow(unsafe_code)]
pub fn lower() -> bool {
    use std::ffi::c_void;

    #[repr(C)]
    struct SidAndAttributes {
        sid: *mut c_void,
        attributes: u32,
    }

    #[link(name = "advapi32")]
    extern "system" {
        fn OpenProcessToken(process: *mut c_void, access: u32, token: *mut *mut c_void) -> i32;
        fn SetTokenInformation(token: *mut c_void, class: u32, info: *const c_void, length: u32) -> i32;
        fn ConvertStringSidToSidW(text: *const u16, sid: *mut *mut c_void) -> i32;
        fn GetLengthSid(sid: *mut c_void) -> u32;
    }
    #[link(name = "kernel32")]
    extern "system" {
        fn GetCurrentProcess() -> *mut c_void;
        fn CloseHandle(handle: *mut c_void) -> i32;
        fn LocalFree(memory: *mut c_void) -> *mut c_void;
    }
    const TOKEN_ADJUST_DEFAULT: u32 = 0x0080;
    const TOKEN_QUERY: u32 = 0x0008;
    const TOKEN_INTEGRITY_LEVEL: u32 = 25;
    const SE_GROUP_INTEGRITY: u32 = 0x20;

    let name: Vec<u16> = "S-1-16-4096\0".encode_utf16().collect();
    // SAFETY: every pointer passed is valid for the call; the SID and the token are
    // released exactly once, and only after they were obtained.
    unsafe {
        let mut sid: *mut c_void = std::ptr::null_mut();
        if ConvertStringSidToSidW(name.as_ptr(), &mut sid) == 0 {
            return false;
        }
        let mut token: *mut c_void = std::ptr::null_mut();
        let mut done = false;
        if OpenProcessToken(GetCurrentProcess(), TOKEN_ADJUST_DEFAULT | TOKEN_QUERY, &mut token) != 0 {
            let label = SidAndAttributes { sid, attributes: SE_GROUP_INTEGRITY };
            let length = std::mem::size_of::<SidAndAttributes>() as u32 + GetLengthSid(sid);
            done = SetTokenInformation(token, TOKEN_INTEGRITY_LEVEL, (&label as *const SidAndAttributes).cast(), length) != 0;
            CloseHandle(token);
        }
        LocalFree(sid);
        done
    }
}

#[cfg(not(windows))]
pub fn lower() -> bool {
    false
}
