"""Windows 实际 Tk 布局与原生 WM_DROPFILES 回归，不连接设备或写入固件。"""
import ctypes
from ctypes import wintypes
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from esp32_flasher_gui import Esp32FlasherApp, DEVELOPER_MODE, USER_MODE
from file_drop import firmware_drop_target
from test_ota import image_bytes


class UiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = Esp32FlasherApp(auto_discovery=False)
        cls.app.title("Ys元思烧录平台 · 自动回归")
        cls.temp = tempfile.TemporaryDirectory()
        cls.bin = Path(cls.temp.name) / "中文 固件.bin"
        cls.bin.write_bytes(image_bytes())
        cls.zip = Path(cls.temp.name) / "中文 固件包.zip"
        with zipfile.ZipFile(cls.zip, "w") as archive:
            archive.writestr("firmware.bin", b"firmware")
    @classmethod
    def tearDownClass(cls):
        cls.app.universal_page.close_resources();cls.app.headband_page.close_resources()
        cls.app.destroy()
        cls.temp.cleanup()

    def pump(self):
        for _ in range(4):
            self.app.update(); time.sleep(.025)

    def test_small_window_fixed_actions_and_scroll_content(self):
        app = self.app
        for width, height in [(580,460),(620,530),(880,730)]:
            app.geometry(f"{round(width*app.ui_scale)}x{round(height*app.ui_scale)}")
            for page in (0,1):
                app.show_page(app.universal_page if page == 0 else app.ota_page)
                for mode in ([USER_MODE,DEVELOPER_MODE] if page==0 else [USER_MODE]):
                    app.universal_page.developer_mode.set(mode==DEVELOPER_MODE);app.universal_page.developer_changed()
                    app.universal_page.image_name.set('很长的固件名称_'*12+'firmware.zip')
                    app.ota_page.status.set("正在验证设备并等待恢复网络。"*8)
                    self.pump()
                    buttons = [app.universal_page.start] if page==0 else [app.ota_page.start_button,app.ota_page.stop_button]
                    for button in buttons:
                        self.assertTrue(button.winfo_ismapped())
                        self.assertGreater(button.winfo_height(),20)
                        self.assertGreaterEqual(button.winfo_rootx(),app.winfo_rootx())
                        self.assertLessEqual(button.winfo_rootx()+button.winfo_width(),app.winfo_rootx()+app.winfo_width())
                        self.assertLessEqual(button.winfo_rooty()+button.winfo_height(),app.winfo_rooty()+app.winfo_height())
            self.assertTrue(app.page_watermark.hwnd)

    def native_drop(self, path):
        class DropFiles(ctypes.Structure):
            _fields_=[("offset",wintypes.DWORD),("point",wintypes.POINT),("nonclient",wintypes.BOOL),("wide",wintypes.BOOL)]
        header=DropFiles(ctypes.sizeof(DropFiles),wintypes.POINT(),False,True)
        paths=path if isinstance(path,(list,tuple)) else [path]
        raw=bytes(header)+("\0".join(str(p) for p in paths)+"\0\0").encode("utf-16-le")
        kernel=ctypes.WinDLL("kernel32")
        kernel.GlobalAlloc.argtypes=[wintypes.UINT,ctypes.c_size_t]; kernel.GlobalAlloc.restype=ctypes.c_void_p
        kernel.GlobalLock.argtypes=[ctypes.c_void_p];kernel.GlobalLock.restype=ctypes.c_void_p
        kernel.GlobalUnlock.argtypes=[ctypes.c_void_p]
        handle=kernel.GlobalAlloc(0x42,len(raw))
        pointer=kernel.GlobalLock(handle);ctypes.memmove(pointer,raw,len(raw));kernel.GlobalUnlock(handle)
        user=ctypes.WinDLL("user32")
        user.SendMessageW.argtypes=[wintypes.HWND,wintypes.UINT,ctypes.c_size_t,ctypes.c_ssize_t]
        user.SendMessageW.restype=ctypes.c_ssize_t
        user.SendMessageW(self.app.file_drop.hwnd,0x233,handle,0)
        self.pump()  # DragFinish 由生产回调释放 HDROP。

    def test_native_unicode_file_drop_routes_bin_and_zip(self):
        self.native_drop(self.bin)
        self.assertEqual(self.app.ota_page.firmware.get(),str(self.bin.resolve()))
        self.assertEqual(self.app.notebook.index("current"),0)
        self.assertEqual(self.app.universal_page.preset.get(),'AirHand')
        self.assertEqual(self.app.universal_page.base.get(),'0x10000')
        self.assertFalse(self.app.ota_page.running)
        self.native_drop(self.zip)
        self.assertEqual(self.app.universal_page.esp_package.source,str(self.zip.resolve()))
        self.assertEqual(self.app.notebook.index("current"),0)
        self.assertTrue(self.app.universal_page.queue_tree.get_children())
        self.assertFalse(self.app.running)

    def test_drop_rejects_multiple_and_busy_does_not_replace_firmware(self):
        with self.assertRaises(ValueError): firmware_drop_target([str(self.bin),str(self.zip)])
        previous=self.app.ota_page.firmware.get()
        self.app.ota_page.scanning=True
        try:
            with patch("esp32_flasher_gui.messagebox.showinfo"):
                self.app.load_dropped_files([str(self.bin)])
        finally: self.app.ota_page.scanning=False
        self.assertEqual(self.app.ota_page.firmware.get(),previous)

    def test_universal_and_headband_scans_have_selectable_results(self):
        app=self.app
        for page in (app.universal_page,app.headband_page):
            app.show_page(page)
            page.connection.set('')
            if not page.ble:
                page.preset.set('ESP');page.profile_changed()
            page.events.put(('devices',[{'id':'test-id','kind':'串口','name':'test-device','target':'待核验'}]))
            self.pump()
            self.assertEqual(page.connection_box.cget('values'),('test-device',))
            self.assertEqual(page.connection.get(),'test-id')
            app.geometry(f'{round(580*app.ui_scale)}x{round(460*app.ui_scale)}')
            self.pump()
            self.assertTrue(page.start.winfo_ismapped())
            self.assertLessEqual(page.start.winfo_rooty()+page.start.winfo_height(), app.winfo_rooty()+app.winfo_height())

    def test_refined_layout_no_step_diagram_and_error_keeps_actions_visible(self):
        app=self.app
        self.assertFalse(hasattr(app,'serial_flow'))
        self.assertFalse(hasattr(app.ota_page,'flow'))
        for page in (app.universal_page,app.headband_page):
            app.show_page(page)
            self.assertFalse(hasattr(page,'flow'))
            app.geometry(f'{round(580*app.ui_scale)}x{round(460*app.ui_scale)}')
            page.events.put(('done','失败：连接未建立。'+('检查目标设备。'*300)))
            self.pump()
            self.assertLessEqual(len(page.status.get()),160)
            self.assertIn('检查目标设备',page.log.get('1.0','end'))
            self.assertTrue(page.log.winfo_manager())
            self.assertLessEqual(page.start.winfo_rooty()+page.start.winfo_height(),app.winfo_rooty()+app.winfo_height())
            self.assertLessEqual(page.scroll.winfo_rooty()+page.scroll.winfo_height(),page.start.master.winfo_rooty())

    def test_drop_accepts_all_advertised_formats_case_insensitive(self):
        for extension,route in [('.ZIP','serial'),('.BIN','ota'),('.HEX','universal'),('.ELF','universal'),('.AXF','universal'),('.GBL','headband')]:
            path=Path(self.temp.name)/('格式检查'+extension);path.write_bytes(b'fixture')
            self.assertEqual(firmware_drop_target([str(path)])[0],route)
        path=Path(self.temp.name)/'bad.txt';path.touch()
        with self.assertRaises(ValueError):firmware_drop_target([str(path)])

    def valid_import_files(self):
        from intelhex import IntelHex
        from test_universal import valid_gbl
        folder=Path(self.temp.name)
        hexfile=folder/'中文 固件.HEX';data=IntelHex();data.puts(0x6000,b'1234');data.write_hex_file(str(hexfile))
        gbl=folder/'中文 固件.GBL';gbl.write_bytes(valid_gbl())
        return hexfile,gbl

    def test_native_hex_and_gbl_drop_imports_validated_image(self):
        hexfile,gbl=self.valid_import_files()
        self.native_drop(hexfile)
        self.assertEqual(self.app.universal_page.image.get(),str(hexfile.resolve()))
        self.assertIs(self.app.wired,self.app.universal_page)
        self.native_drop(gbl)
        self.assertEqual(self.app.headband_page.image.get(),str(gbl.resolve()))
        self.assertEqual(self.app.wireless.choice.get(),'蓝牙 OTA')
        self.assertEqual(self.app.headband_page.version.get(),'V1.0.6-imu')

    def test_manual_picker_uses_same_validation_and_page_routing(self):
        hexfile,gbl=self.valid_import_files()
        for path,chooser,page in [(hexfile,self.app.choose_firmware,self.app.universal_page),(gbl,self.app.universal_page.choose_image,self.app.headband_page)]:
            with patch('esp32_flasher_gui.filedialog.askopenfilenames',return_value=(str(path),)):
                chooser()
            self.pump()
            variable=page.firmware if page is self.app.ota_page else page.image
            self.assertEqual(variable.get(),str(path.resolve()))
        with patch('ota_ui.filedialog.askopenfilename',return_value=str(self.bin)):
            self.app.ota_page.choose_firmware()
        self.assertEqual(self.app.ota_page.firmware.get(),str(self.bin.resolve()))

    def test_single_physical_port_is_selected_among_virtual_ports(self):
        page=self.app.universal_page
        page.devices=[];page.connection.set('');page.preset.set('AirHand');page.profile_changed()
        page.lost_connection=''
        rows=[{'id':'COM20','name':'Virtual port','kind':'串口','ready':True,'physical':False,'transport':'虚拟/系统'},
              {'id':'COM7','name':'USB-SERIAL CH340K (COM7)','kind':'串口','ready':True,'physical':True,'transport':'USB'}]
        page.update_devices(rows)
        self.assertEqual(page.connection.get(),'COM7')
        self.assertEqual(page.connection_box.cget('values')[0],'USB-SERIAL CH340K')
        self.assertIn('COM7',page.device_info.cget('text'))
        page.connection.set('COM20');page.update_devices(rows,automatic=True)
        self.assertEqual(page.connection.get(),'COM20')
        page.devices=[];page.connection.set('');page.preset.set('ESP');page.profile_changed()

    def test_import_airhand_from_headband_selects_serial_without_requiring_rewire(self):
        page=self.app.universal_page
        page.preset.set('头环');page.profile_changed()
        self.assertTrue(page.load_image(self.bin))
        self.assertEqual(page.preset.get(),'AirHand')
        self.assertEqual(page.target.get(),'esp32s3')
        self.assertEqual(page.queue_tree.set('app','address'),'自动识别启动槽')
        page.devices=[];page.connection.set('');page.clear_queue();page.preset.set('ESP');page.profile_changed()

    def test_sleepmon_smpkg_and_zip_share_generic_bluetooth_page(self):
        from test_sleepmon_ota import make_package
        source=make_package(self.temp.name)
        page=self.app.headband_page
        self.app.load_dropped_files([str(source)])
        self.assertEqual(self.app.wireless.choice.get(),'蓝牙 OTA')
        self.assertEqual(page.version.get(),'1.0.72-idname')
        self.assertEqual(str(page.version_entry.cget('state')),'readonly')
        self.assertEqual(page.ble_image.profiles,('sleepmon',))
        page.connection.set('test-address')
        with patch.object(page,'task') as task:
            page.flash();task.assert_called_once()
        renamed=Path(self.temp.name)/'SleepMon 打包.zip';renamed.write_bytes(source.read_bytes())
        self.app.load_dropped_files([str(renamed)])
        for _ in range(8):
            self.pump()
            if not self.app.running:break
        self.assertEqual(self.app.wireless.choice.get(),'蓝牙 OTA')
        self.assertEqual(page.image.get(),str(renamed.resolve()))
        self.assertFalse(self.app.running)
        self.assertIn('SleepMon',page.status.get())
        page.connection.set('')

    def test_ble_firmware_picker_is_generic_and_does_not_route_into_wired(self):
        from test_sleepmon_ota import make_package
        source=make_package(self.temp.name)
        page=self.app.headband_page
        with patch('universal_ui.filedialog.askopenfilename',return_value=str(source)):
            page.choose_image()
        self.assertEqual(page.ble_image.profiles,('sleepmon',))
        self.assertEqual(page.version.get(),'1.0.72-idname')

    def test_invalid_import_preserves_previous_image(self):
        hexfile,_=self.valid_import_files();page=self.app.universal_page
        self.assertTrue(page.load_image(hexfile));previous=page.image.get()
        path=Path(self.temp.name)/'broken.hex';path.write_text(':040000003132333400\n:00000001FF\n')
        with patch('universal_ui.messagebox.showerror') as error:
            self.app.load_dropped_files([str(path)])
            error.assert_called_once()
        self.assertEqual(page.image.get(),previous)

    def test_cross_page_task_blocks_manual_and_drop_replacement(self):
        hexfile,gbl=self.valid_import_files();app=self.app;app.running=True
        try:
            with patch('esp32_flasher_gui.messagebox.showinfo'),patch('esp32_flasher_gui.filedialog.askopenfilenames') as picker:
                app.headband_page.choose_image();picker.assert_not_called()
            self.assertFalse(app.universal_page.load_image(hexfile))
            self.assertFalse(app.headband_page.load_image(gbl))
        finally:app.running=False

    def test_flash_without_confirmation_still_validates_current_target(self):
        page=self.app.universal_page
        page.initial_setup.set(False);page.preset.set('头环');page.profile_changed()
        image,_=self.valid_import_files();self.assertTrue(page.load_image(image));page.connection.set('123')
        self.assertFalse(hasattr(page,'verified'))
        with patch.object(page,'task') as task,patch('universal_ui.messagebox.showinfo') as info:
            page.flash();task.assert_called_once();info.assert_not_called()
        page.target.set('wrong-chip')
        with patch.object(page,'task') as task,patch('universal_ui.messagebox.showerror') as error:
            page.flash();task.assert_not_called();error.assert_called_once()
        page.connection.set('');page.preset.set('ESP');page.profile_changed()

    def test_oversize_gbl_is_rejected_before_file_read(self):
        path=Path(self.temp.name)/'large.gbl'
        with path.open('wb') as stream:stream.truncate(196609)
        with patch('universal_ui.messagebox.showerror'),patch.object(Path,'read_bytes',side_effect=AssertionError('must not read')):
            self.assertFalse(self.app.headband_page.load_image(path))

    def test_replaced_gbl_is_rejected_even_if_version_string_stays_the_same(self):
        from build_ota_gbl import build_gbl, read_gbl
        _,path=self.valid_import_files();page=self.app.headband_page
        self.assertTrue(page.load_image(path))
        _,payload=read_gbl(path)
        changed=bytearray(payload);changed[-1]^=1
        path.write_bytes(build_gbl(changed))
        page.connection.set('test-address')
        with patch.object(page,'task') as task,patch('universal_ui.messagebox.showerror') as error:
            page.flash()
            task.assert_not_called()
            self.assertIn('导入后已变更',str(error.call_args))
        page.connection.set('')

    def test_zip_classification_failure_is_reported_without_replacing_queue(self):
        page=self.app.universal_page
        previous=page.image.get()
        with patch('headband_package.is_headband_zip',side_effect=NotImplementedError('不支持的压缩格式')):
            self.app.load_dropped_files([str(self.zip)])
            self.assertTrue(self.app.running)
            self.pump()
        self.assertFalse(self.app.running)
        self.assertEqual(page.image.get(),previous)
        self.assertIn('不支持的压缩格式',page.status.get())

    def test_headband_first_deployment_requires_bootloader_before_task(self):
        page=self.app.universal_page
        page.initial_setup.set(False);page.preset.set('头环');page.profile_changed()
        self.assertFalse(page.initial_setup.get())
        hexfile,_=self.valid_import_files();self.assertTrue(page.load_image(hexfile))
        page.connection.set('123');page.initial_setup.set(True);page.deployment_changed()
        page.bootloader.set('')
        with patch.object(page,'task') as task,patch('universal_ui.messagebox.showerror') as error:
            page.flash();task.assert_not_called();error.assert_called_once()
        page.initial_setup.set(False);page.deployment_changed();page.preset.set('ESP');page.profile_changed()

    def test_drag_bootloader_in_initial_mode_keeps_application_selection(self):
        import struct
        page=self.app.universal_page;page.preset.set('头环');page.profile_changed()
        hexfile,_=self.valid_import_files();self.assertTrue(page.load_image(hexfile));previous=page.image.get()
        boot=Path(self.temp.name)/'Bootloader.bin';data=bytearray(64);struct.pack_into('<II',data,0,0x20008000,0x21);boot.write_bytes(data)
        page.initial_setup.set(True);page.deployment_changed();self.native_drop(boot)
        self.assertEqual(page.bootloader.get(),str(boot.resolve()));self.assertEqual(page.image.get(),previous)
        page.writing=True;page.events.put(('done','烧录及校验完成'));self.pump()
        self.assertTrue(page.initial_setup.get());page.writing=False
        page.preset.set('ESP');page.profile_changed();page.preset.set('头环');page.profile_changed()
        self.assertTrue(page.initial_setup.get())
        with patch.object(page,'task') as task,patch('universal_ui.messagebox.showinfo') as info:
            page.connection.set('123');page.flash();task.assert_called_once();info.assert_not_called()
        page.initial_setup.set(False);page.deployment_changed();page.preset.set('ESP');page.profile_changed()

    def test_selected_page_matches_visible_stack_after_adding_pages(self):
        from layout import PageSelector
        from tkinter import ttk
        group=PageSelector(self.app,'方式')
        try:
            first=ttk.Frame(group.host);second=ttk.Frame(group.host)
            group.add('first',first);group.add('second',second)
            self.assertEqual(group.choice.get(),'first')
            self.assertIs(group.host.winfo_children()[-1],first)
            group.select(second)
            self.assertEqual(group.choice.get(),'second')
            self.assertIs(group.host.winfo_children()[-1],second)
        finally:group.destroy()

    def test_narrow_window_reflows_fields_and_scales_typography(self):
        app=self.app;page=app.universal_page
        for width,narrow,font in ((580,True,10),(880,False,11),(1200,False,12)):
            app.geometry(f'{round(width*app.ui_scale)}x{round(580*app.ui_scale)}')
            app.show_page(page);self.pump();app.apply_responsive();self.pump()
            self.assertEqual(page.narrow,narrow)
            self.assertEqual(app.font_size,font)
            self.assertEqual(int(page.backend_box.grid_info()['column']),0 if narrow else 1)
            self.assertGreater(page.backend_box.winfo_width(),200*app.ui_scale)
            self.assertLessEqual(page.start.winfo_rootx()+page.start.winfo_width(),app.winfo_rootx()+app.winfo_width())
        app.geometry(f'{round(880*app.ui_scale)}x{round(730*app.ui_scale)}');self.pump()

    def test_downloaders_are_selected_only_for_matching_backend_and_stable_refresh(self):
        page=self.app.universal_page;page.connection.set('');page.preset.set('头环');page.profile_changed()
        rows=[{'id':'123','kind':'J-Link SWD','name':'J-Link CE','target':'需选择型号'},
              {'id':'COM5','kind':'串口','name':'JLink CDC','target':'未知'}]
        page.update_devices(rows)
        self.assertEqual(page.connection.get(),'123')
        self.assertIn('1 个下载器',str(page.device_info.cget('text')))
        before=page.connection_name.get();page.update_devices(rows,automatic=True)
        self.assertEqual(page.connection_name.get(),before)
        rows=rows+[dict(rows[0],id='456')];page.update_devices(rows,automatic=True)
        self.assertEqual(page.connection.get(),'123')
        page.devices=[];page.connection.set('');page.preset.set('ESP');page.profile_changed()
        page.update_devices(rows)
        self.assertEqual(page.connection.get(),'COM5')
        page.devices=[];page.connection.set('')

    def test_headband_multi_file_drop_shows_boot_application_and_project_queue(self):
        import struct
        from intelhex import IntelHex
        root=Path(self.temp.name)
        files=[]
        for name,address in [('应用.hex',0x6000),('引导.hex',0)]:
            data=bytearray(64);struct.pack_into('<II',data,0,0x20008000,address+0x21)
            ih=IntelHex();ih.puts(address,bytes(data));path=root/name;ih.write_hex_file(str(path));files.append(path)
        project=root/'配置.jflash';project.write_text('ChipName = "Silicon Labs EFR32BG22CxxxF512"\nTargetIF = 1');files.append(project)
        self.native_drop(files)
        page=self.app.universal_page
        self.assertTrue(page.initial_setup.get())
        self.assertEqual(page.queue_tree.get_children(),('boot','app','project'))
        self.assertEqual(page.queue_tree.set('app','file'),'应用.hex')
        self.assertEqual(page.queue_tree.set('project','state'),'参考')
        self.assertFalse(self.app.running)
        page.writing=True
        for line in ['J-Link>loadfile "region-0.bin" 0x0','J-Link>verifybin "region-0.bin" 0x0','Verify successful.','J-Link>loadfile "region-1.bin" 0x6000']:
            page.events.put(('log',line))
        self.pump()
        self.assertEqual(page.queue_tree.set('boot','state'),'已完成')
        self.assertEqual(page.queue_tree.set('app','state'),'烧录中')
        page.events.put(('done','失败：模拟校验失败'));self.pump()
        self.assertEqual(page.queue_tree.set('app','state'),'失败')
        page.writing=False;page.clear_queue();page.preset.set('ESP');page.profile_changed()

    def test_device_picker_shows_names_and_keeps_raw_identifier_internal(self):
        page=self.app.universal_page
        page.connection.set('');page.preset.set('头环');page.profile_changed()
        page.update_devices([{'id':'69400793','kind':'J-Link SWD','name':'J-Link CE','target':'待核验'}])
        self.assertEqual(page.connection_name.get(),'J-Link CE')
        self.assertEqual(page.connection.get(),'69400793')
        self.assertEqual(page.connection_box.cget('values'),('J-Link CE',))
        page.update_devices([{'id':'69400793','kind':'J-Link SWD','name':'J-Link CE','target':'待核验'},
                             {'id':'22222222','kind':'J-Link SWD','name':'J-Link CE','target':'待核验'}])
        labels=page.connection_box.cget('values')
        self.assertEqual(labels,('J-Link CE · 设备 1','J-Link CE · 设备 2'))
        page.connection_name.set(labels[1]);self.assertEqual(page.connection.get(),'22222222')
        page.devices=[];page.connection.set('');page.preset.set('ESP');page.profile_changed()

    def test_button_toggles_show_clear_selected_state_and_keep_mode(self):
        from tkinter import ttk
        app=self.app;page=app.universal_page;page.preset.set('头环');page.profile_changed()
        page.advanced_open.set(False);page.toggle_advanced()
        page.advanced_toggle.invoke();self.pump()
        self.assertTrue(page.advanced_open.get())
        self.assertTrue(page.advanced_toggle.instate(['selected']))
        self.assertIn('已展开',page.advanced_toggle.cget('text'))
        self.assertTrue(page.advanced.winfo_manager())
        page.mode_buttons[1].invoke()
        self.assertTrue(page.initial_setup.get())
        self.assertTrue(page.mode_buttons[1].instate(['selected']))
        self.assertFalse(page.mode_buttons[0].instate(['selected']))
        style=ttk.Style(app)
        for name in ('Mode.TRadiobutton','Toggle.TCheckbutton','Choice.TRadiobutton'):
            self.assertEqual(style.lookup(name,'background',('selected',)),'#007e78')
            self.assertEqual(style.lookup(name,'foreground',('selected',)),'#ffffff')
            self.assertNotIn('indicator',str(style.layout(name)))
        page.advanced_toggle.invoke();self.assertFalse(page.advanced_open.get())
        self.assertIn('已收起',page.advanced_toggle.cget('text'))
        self.assertTrue(page.initial_setup.get())
        page.mode_buttons[0].invoke();page.preset.set('ESP');page.profile_changed()

    def test_custom_scrollbar_keeps_native_thumb_drag_and_shared_styles(self):
        from tkinter import ttk
        app=self.app;page=app.universal_page;app.show_page(page)
        app.geometry(f'{round(580*app.ui_scale)}x{round(460*app.ui_scale)}')
        page.advanced_open.set(True);page.toggle_advanced();page.log.grid()
        self.pump();bar=page.scroll.scrollbar;canvas=page.scroll.canvas;canvas.yview_moveto(0);self.pump()
        self.assertEqual(bar.cget('style'),'App.Vertical.TScrollbar')
        x=bar.winfo_width()//2
        positions=[y for y in range(bar.winfo_height()) if 'thumb' in bar.identify(x,y)]
        self.assertTrue(positions)
        self.assertLess(len(positions),bar.winfo_height())
        y=(positions[0]+positions[-1])//2;destination=min(bar.winfo_height()-5,y+round(55*app.ui_scale))
        before=canvas.yview()[0]
        bar.event_generate('<ButtonPress-1>',x=x,y=y)
        bar.event_generate('<B1-Motion>',x=x,y=destination)
        bar.event_generate('<ButtonRelease-1>',x=x,y=destination)
        self.pump();self.assertGreater(canvas.yview()[0],before)
        def scrollbars(widget):
            for child in widget.winfo_children():
                if isinstance(child,ttk.Scrollbar):yield child
                yield from scrollbars(child)
        for scrollbar in scrollbars(app):
            expected='App.Horizontal.TScrollbar' if str(scrollbar.cget('orient'))=='horizontal' else 'App.Vertical.TScrollbar'
            self.assertEqual(scrollbar.cget('style'),expected)
        page.log.grid_remove();page.advanced_open.set(False);page.toggle_advanced();canvas.yview_moveto(0)

    def test_unified_workspace_and_developer_address_edit_rolls_back_invalid_values(self):
        app=self.app;page=app.universal_page
        self.assertIs(app.wired,page);self.assertFalse(hasattr(app.wired,'choices'))
        page.load_esp_package(self.zip)
        for _ in range(12):
            self.pump()
            if not app.running:break
        self.assertIsNotNone(page.esp_package)
        page.developer_mode.set(True);page.developer_changed();self.pump()
        self.assertTrue(page.developer_fields.winfo_manager())
        page.queue_tree.selection_set('esp0')
        with patch('tkinter.simpledialog.askstring',return_value='0x1000'):
            page.edit_address()
        self.assertEqual(page.esp_package.entries[0].address,0x1000)
        page.queue_tree.selection_set('esp0')
        with patch('tkinter.simpledialog.askstring',return_value='-1'),patch('universal_ui.messagebox.showerror') as error:
            page.edit_address();error.assert_called_once()
        self.assertEqual(page.esp_package.entries[0].address,0x1000)
        page.erase.set(True);page.developer_mode.set(False);page.developer_changed()
        self.assertFalse(page.erase.get());self.assertFalse(page.developer_fields.winfo_manager())
        page.clear_queue()

    def test_logs_are_batched_bounded_and_stopped_jobs_not_marked_successful(self):
        page=self.app.universal_page
        if page.drain_timer:page.after_cancel(page.drain_timer)
        for i in range(5000):page.events.put(('log',f'line {i}'))
        page.drain()
        self.assertGreater(page.events.qsize(),4000)
        for _ in range(34):
            if page.drain_timer:page.after_cancel(page.drain_timer)
            page.drain()
        self.assertLessEqual(int(page.log.index('end-1c').split('.')[0]),4001)
        image,_=self.valid_import_files();page.preset.set('ESP');page.profile_changed();page.load_image(image)
        page.writing=True;page.active_queue_key='app';page.events.put(('done','已停止：用户停止串口任务'))
        self.pump()
        self.assertEqual(page.queue_tree.set('app','state'),'已停止')
        self.assertFalse(page.writing)

    def test_disconnected_device_does_not_silently_switch_to_other_probe(self):
        page=self.app.universal_page;page.devices=[];page.connection.set('');page.preset.set('头环');page.profile_changed()
        a={'id':'a','kind':'J-Link SWD','name':'Probe','target':'未知'};b=dict(a,id='b')
        page.update_devices([a,b]);page.connection.set('a')
        page.update_devices([b],automatic=True)
        self.assertEqual(page.connection.get(),'')
        page.update_devices([dict(b, target='第二次扫描')],automatic=True)
        page.update_devices([b])
        self.assertEqual(page.connection.get(),'')
        self.assertIn('原设备已断开',page.device_info.cget('text'))
        page.connection_name.set('Probe')
        self.assertEqual(page.connection.get(),'b')
        page.devices=[];page.connection.set('');page.preset.set('ESP');page.profile_changed()

    def test_watermark_moves_reuse_bitmap(self):
        app=self.app;mark=app.page_watermark;app.update();mark.render()
        original_image=mark.image
        with patch.object(mark,'_update_layer',wraps=mark._update_layer) as upload:
            x,y=app.winfo_x(),app.winfo_y()
            for delta in range(1,10):
                app.geometry(f'+{x+delta}+{y}');app.update();mark.render()
            self.assertEqual(upload.call_count,0)
            self.assertIs(mark.image,original_image)
            app.geometry(f'+{x}+{y}');app.update();mark.render()

    def test_failed_background_package_import_preserves_previous_queue(self):
        import json
        app=self.app;page=app.universal_page;page.preset.set('ESP');page.profile_changed()
        page.load_esp_package(self.zip)
        for _ in range(12):
            self.pump()
            if not app.running:break
        previous=page.esp_package;original=page.image.get()
        bad=Path(self.temp.name)/'bad-package.zip'
        with zipfile.ZipFile(bad,'w') as z:z.writestr('flasher_args.json',json.dumps({'flash_files':{'0':'missing.bin'}}))
        page.load_esp_package(bad)
        self.assertTrue(page.start.instate(['disabled']))
        for _ in range(12):
            self.pump()
            if not app.running:break
        self.assertIs(page.esp_package,previous)
        self.assertEqual(page.image.get(),original)
        self.assertTrue(page.status.get().startswith('失败'))
        page.clear_queue()

    def test_usb_repair_item_is_visible_but_blocks_flash_before_starting_task(self):
        page=self.app.universal_page;page.devices=[];page.connection.set('');page.preset.set('头环');page.profile_changed()
        row={'id':'pnp:missing','name':'J-Link','kind':'USB 待修复','backends':['jlink'],'ready':False,'target':'未安装驱动（代码 28）'}
        page.update_devices([row]);self.assertEqual(page.connection.get(),'')
        label=page.connection_box.cget('values')[0];self.assertIn('需处理',label)
        page.connection_name.set(label)
        with patch.object(page,'task') as task,patch('universal_ui.messagebox.showerror') as error:
            page.flash();task.assert_not_called();error.assert_called_once()
        page.devices=[];page.connection.set('');page.preset.set('ESP');page.profile_changed()

    def test_driver_diagnostics_refresh_and_cancel_do_not_modify_system_or_reuse_old_log(self):
        from driver_manager import DriverDialog
        snapshot={'devices':[],'usb':[],'tools':{'jlink':''},'jlinkDll':''}
        app=self.app
        with patch('universal.discovery_snapshot',return_value=snapshot),patch('driver_manager.install_driver',side_effect=RuntimeError('已取消管理员授权')):
            dialog=DriverDialog(app)
            try:
                for _ in range(6):self.pump()
                self.assertFalse(dialog.checking)
                self.assertGreater(len(dialog.tree.get_children()),0)
                from display import work_area
                left,top,right,bottom=work_area(app)
                self.assertGreaterEqual(dialog.winfo_rootx(),left)
                self.assertGreaterEqual(dialog.winfo_rooty(),top)
                for button in dialog.buttons:
                    self.assertEqual(int(button.cget('width')),0)
                    self.assertLessEqual(button.winfo_rootx()+button.winfo_width(),dialog.winfo_rootx()+dialog.winfo_width())
                dialog.last_log='old-install.log';dialog.install('jlink')
                for _ in range(6):self.pump()
                self.assertFalse(dialog.installing);self.assertFalse(app.running)
                self.assertIsNone(dialog.last_log);self.assertIn('取消',dialog.status.get())
            finally:dialog.close()

    def test_unified_firmware_label_uses_available_width(self):
        app=self.app;page=app.universal_page
        from tkinter import ttk
        for width in (580,880):
            app.geometry(f'{round(width*app.ui_scale)}x{round(580*app.ui_scale)}');app.show_page(page)
            page.image_name.set('选择文件或直接拖入窗口，导入后再开始烧录。');self.pump()
            def labels(widget):
                for child in widget.winfo_children():
                    if isinstance(child,ttk.Label) and str(child.cget('textvariable'))==str(page.image_name):yield child
                    yield from labels(child)
            label=next(labels(page))
            self.assertGreater(label.winfo_width(),300*app.ui_scale)
            self.assertLess(label.winfo_height(),70*app.ui_scale)

    def test_job_parameter_lock_restores_readonly_combobox(self):
        page=self.app.universal_page
        before=str(page.backend_box.cget('state'))
        page.lock_inputs()
        self.assertEqual(str(page.backend_box.cget('state')),'disabled')
        self.assertEqual(str(page.connection_box.cget('state')),'disabled')
        page.unlock_inputs()
        self.assertEqual(str(page.backend_box.cget('state')),before)
        self.assertEqual(str(page.connection_box.cget('state')),'normal')

    def test_scan_merge_keeps_versions_and_marks_missing_without_removing(self):
        page=self.app.ota_page
        page.tree.delete(*page.tree.get_children())
        page.events.put(("scan",["Yshand_1111"]))
        self.pump()
        page.events.put(("device",dict(index=1,count=1,ssid="Yshand_1111",mac="00:00:00:00:11:11",version="v1",state="已识别")))
        self.pump()
        page.events.put(("scan",["Yshand_2222"]))
        page.events.put(("probe_done",dict(count=1,identified=0,ssids=["Yshand_2222"])))
        self.pump()
        rows={page.tree.item(item,"values")[0]:page.tree.item(item,"values") for item in page.tree.get_children()}
        self.assertEqual(rows["Yshand_1111"][2:],("v1","本轮未发现"))
        self.assertIn("Yshand_2222",rows)

    def test_ota_terminal_status_keeps_error_and_network_warning(self):
        page=self.app.ota_page
        page.running=True
        page.events.put(('batch_error','报告目录不可写'))
        self.pump()
        self.assertFalse(page.running)
        self.assertEqual(page.status.get(),'报告目录不可写')
        page.running=True
        page.events.put(('done',{'results':[], 'warning':'请手动恢复原 Wi-Fi'}))
        self.pump()
        self.assertIn('请手动恢复原 Wi-Fi',page.status.get())

    def test_driver_diagnostics_button_reuses_window(self):
        app=self.app
        with patch('universal.discovery_snapshot',return_value={'devices':[],'usb':[],'tools':{}}):
            app.show_drivers()
            try:
                first=app.driver_dialog
                app.show_drivers()
                self.assertIs(app.driver_dialog,first)
            finally:
                app.driver_dialog.close()


if __name__ == "__main__": unittest.main()
