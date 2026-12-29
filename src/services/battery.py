class BatteryService:
    def read_pct(self):
        """Return battery percentage (0-100), or None when on USB with battery cut."""
        from drivers.battery import read_battery_pct
        return read_battery_pct()

    def on_usb(self):
        """True if USB VBUS is present (charging or connected for flashing)."""
        from drivers.battery import usb_connected
        return usb_connected()
